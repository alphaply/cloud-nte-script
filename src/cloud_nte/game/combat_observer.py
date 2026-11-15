"""Independent latest-frame vision and low-rate OCR validation for combat."""

import asyncio
import re
import time
from dataclasses import replace

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_capture import TILES, VideoTileSource
from cloud_nte.game.combat_hud import observe_fast, parse_health
from cloud_nte.game.combat_signals import SignalWatch
from cloud_nte.game.visual import TextHit, normalized_text


def white_mask(pixels):
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    return (((hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 185)) * 255).astype(np.uint8)


def text_hits(result, name):
    x, y, _, _, _, _ = TILES[name]
    return [
        TextHit(
            text,
            score,
            (np.mean(np.array(box)[:, 0]) + x) / 1920,
            (np.mean(np.array(box)[:, 1]) + y) / 1080,
            np.ptp(np.array(box)[:, 0]) / 1920,
            np.ptp(np.array(box)[:, 1]) / 1080,
        )
        for text, score, box in zip(result["texts"], result["scores"], result["boxes"])
    ]


class CombatObserver:
    def __init__(self, game, *, regions=None):
        self.game = game
        self.source = VideoTileSource(game)
        self.capture_regions = dict(regions or {})
        if self.capture_regions:
            self.source.set_extra_regions(self.capture_regions)
        self.latest = self.hud = None
        self.gate = False
        self.anchors = []
        self.error = self.outcome = self.progress = None
        self.request = asyncio.Event()
        self.tasks = []
        self.frames = self.ocr_calls = 0
        self.latencies = []
        self.first_at = self.last_at = None
        self.missing_since = None
        self.health_cache = None
        self.ocr_task = None
        self.signals = SignalWatch()
        self.recognition_ms = []
        self.mechanic_adapter = None
        self.mechanic_reading = None
        self.mechanic_deadline = 0

    def set_mechanic(self, adapter=None, deadline=0):
        self.mechanic_adapter = adapter
        self.mechanic_reading = None
        self.mechanic_deadline = deadline
        self.source.set_extra_regions(
            {**self.capture_regions, **(adapter.regions if adapter else {})}
        )

    def needs_reference(self):
        return not self.anchors

    def input_allowed(self, tiles, visible):
        return visible and self.progress is not None and self.progress[0] < self.progress[1]

    async def start(self):
        self.tasks = [asyncio.create_task(self._produce()), asyncio.create_task(self._status())]

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.ocr_task is not None:
            await asyncio.gather(self.ocr_task, return_exceptions=True)
        await self.source.close()

    def check(self):
        if self.error:
            raise self.error
        for task in self.tasks:
            if task.done() and not task.cancelled() and task.exception():
                raise task.exception()

    def matches(self, tiles):
        if not self.anchors:
            return False
        mask = white_mask(tiles.tile("counter"))
        for (x, y, w, h), template in self.anchors:
            region = mask[max(0, y - 2) : y + h + 2, max(0, x - 2) : x + w + 2]
            if min(region.shape) == 0 or region.shape[0] < h or region.shape[1] < w:
                return False
            score = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED).max()
            if score < 0.78:
                return False
        return True

    async def _produce(self):
        next_guard, last_new = 0.0, time.monotonic()
        try:
            while True:
                start = time.monotonic()
                if start >= next_guard:
                    await self.game.site.require_identity(self.game.ctx.expected_uid)
                    next_guard = start + 1
                tiles = await self.source.capture()
                if tiles is not None:
                    self.latest = tiles
                    recognition_at = time.perf_counter()
                    reading = self.signals.update(tiles, observe_fast(tiles))
                    if self.mechanic_adapter:
                        self.mechanic_reading = self.mechanic_adapter.observe(tiles, reading)
                    if reading.health_approximate and self.health_cache:
                        slot, hp, maximum, at = self.health_cache
                        if slot == reading.active_slot and start - at < 1.5:
                            reading = replace(reading, hp=hp, hp_max=maximum)
                    self.hud = reading
                    visible = self.matches(tiles)
                    if self.gate and not visible or self.needs_reference():
                        self.request.set()
                    self.gate = self.input_allowed(tiles, visible)
                    self.recognition_ms.append((time.perf_counter() - recognition_at) * 1000)
                    self.frames += 1
                    self.latencies.append(tiles.latency_ms)
                    self.first_at = self.first_at or start
                    self.last_at = last_new = start
                if start - last_new > 3:
                    raise TaskError("video_stalled", "战斗新帧超过 3 秒未更新，停止输入")
                await asyncio.sleep(max(0.01, 0.1 - (time.monotonic() - start)))
        except Exception as error:
            self.error = error

    async def read_tile(self, tiles, name):
        self.ocr_calls += 1
        self.ocr_task = asyncio.create_task(
            asyncio.to_thread(self.game.vision.text, tiles.tile(name))
        )
        result = await asyncio.shield(self.ocr_task)
        return result, text_hits(result, name)

    async def _status(self):
        try:
            while True:
                try:
                    await asyncio.wait_for(self.request.wait(), timeout=3)
                except TimeoutError:
                    pass
                self.request.clear()
                tiles = self.latest
                if tiles is None:
                    await asyncio.sleep(0.1)
                    continue
                result, hits = await self.read_tile(tiles, "counter")
                labels = [
                    i
                    for i, hit in enumerate(hits)
                    if hit.score >= 0.8 and "剩余敌人数" in normalized_text(hit.text)
                ]
                fractions = [
                    (i, re.search(r"(?<!\d)(\d{1,3})/(\d{1,3})(?!\d)", normalized_text(hit.text)))
                    for i, hit in enumerate(hits)
                    if hit.score >= 0.8
                ]
                fractions = [(i, m) for i, m in fractions if m and 0 < int(m[2]) <= 100]
                progress = (
                    tuple(map(int, fractions[0][1].groups()))
                    if labels and len(fractions) == 1
                    else None
                )
                self.progress = progress
                if progress is not None and progress[0] < progress[1]:
                    mask = white_mask(tiles.tile("counter"))
                    anchors = []
                    for i in set(labels + [fractions[0][0]]):
                        box = np.array(result["boxes"][i])
                        left, top = np.floor(box.min(axis=0)).astype(int)
                        right, bottom = np.ceil(box.max(axis=0)).astype(int)
                        left, top = max(0, left - 1), max(0, top - 1)
                        right, bottom = (
                            min(mask.shape[1], right + 1),
                            min(mask.shape[0], bottom + 1),
                        )
                        template = mask[top:bottom, left:right].copy()
                        if template.size and np.std(template) > 10:
                            anchors.append(((left, top, right - left, bottom - top), template))
                    self.anchors = anchors
                    self.missing_since = None
                    # Re-evaluate against the latest frame, not the old OCR frame.
                    self.gate = bool(self.latest and self.matches(self.latest))
                else:
                    self.gate = False
                    self.anchors = []
                    self.game.current = None
                    if await self.game.find(
                        ["挑战成功", "挑战完成"], (0.2, 0.1, 0.6, 0.55), contains=True, fresh=True
                    ):
                        self.outcome = "cleared"
                        return
                    if await self.game.find(
                        ["挑战失败", "全员倒下", "队伍全灭"], (0.2, 0.15, 0.6, 0.7), contains=True
                    ):
                        raise TaskError("combat_defeat", "已识别战败状态，停止排轴")
                    self.missing_since = self.missing_since or time.monotonic()
                    if (
                        time.monotonic() - self.missing_since > 12
                        and time.monotonic() >= self.mechanic_deadline
                    ):
                        raise TaskError(
                            "combat_result_unconfirmed", "战斗计数或结果持续不明，停止输入"
                        )
                if self.hud and self.hud.health_approximate:
                    _, health_hits = await self.read_tile(tiles, "health")
                    hp, maximum = parse_health(health_hits)
                    if hp is not None:
                        observed = observe_fast(tiles)
                        self.health_cache = (observed.active_slot, hp, maximum, tiles.captured_at)
                # Limit OCR under an ambiguous overlay, even if many new frames arrive.
                await asyncio.sleep(0.3)
        except Exception as error:
            self.error = error
