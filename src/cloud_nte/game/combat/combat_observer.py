"""Independent latest-frame vision and low-rate OCR validation for combat."""

import asyncio
import json
import re
import time
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat.combat_capture import TILES, VideoTileSource
from cloud_nte.game.combat.combat_hud import observe_fast, parse_health
from cloud_nte.game.combat.combat_signals import SignalWatch
from cloud_nte.game.common.visual import TextHit, normalized_text
from cloud_nte.runtime.browser import TaskError


def white_mask(pixels):
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    return (((hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 185)) * 255).astype(np.uint8)


def heading_masks(pixels):
    h, s, v = cv2.split(cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV))
    icon = (h > 80) & (h < 105) & (s > 140) & (v > 100)
    title = (s < 75) & (v > 180)
    return icon.astype(np.uint8), title.astype(np.uint8)


@lru_cache(maxsize=1)
def domain_heading_template():
    path = Path(__file__).resolve().parents[1] / "assets" / "domain_counter_heading.png"
    icon, title = heading_masks(cv2.imread(str(path)))
    return icon[:, :39], title[:, 39:]


def domain_heading_visible(counter):
    """Match the cyan domain icon and the fixed heading at the same offset."""
    if counter.shape[:2] != (119, 270):
        return False
    icon, title = heading_masks(counter[14:61, :190])
    icon_ref, title_ref = domain_heading_template()
    icon_scores = cv2.matchTemplate(icon[:, :47], icon_ref, cv2.TM_CCOEFF_NORMED)
    title_scores = cv2.matchTemplate(title[:, 39:], title_ref, cv2.TM_CCOEFF_NORMED)
    return bool(np.any((icon_scores >= .87) & (title_scores >= .88)))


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


def counter_fractions(result):
    fractions = []
    for i, (text, score) in enumerate(zip(result["texts"], result["scores"])):
        match = re.fullmatch(r"(\d{1,3})/(\d{1,3})", normalized_text(text))
        if score >= 0.8 and match:
            done, total = map(int, match.groups())
            if 0 <= done <= total <= 100 and total > 0:
                fractions.append((i, (done, total)))
    return fractions


def counter_progress(result):
    labels = [
        i
        for i, (text, score) in enumerate(zip(result["texts"], result["scores"]))
        if score >= 0.8 and "剩余敌人数" in normalized_text(text)
    ]
    fractions = counter_fractions(result)
    if labels and len(fractions) == 1:
        return fractions[0][1], labels + [fractions[0][0]]
    return None, labels


async def recover_counter_heading(pixels, result, read_pixels):
    # This strip excludes the numeral row and isolates the static HUD label.
    # On the 万花筒 browser frames the full tile only read 0/5.
    left, top = 32, 14
    label = await read_pixels(pixels[top:58, left:222])
    matches = [
        (score, [[x + left, y + top] for x, y in box])
        for text, score, box in zip(label["texts"], label["scores"], label["boxes"])
        if score >= .85 and normalized_text(text) == "剩余敌人数"
    ]
    if len(matches) != 1:
        return None
    score, box = matches[0]
    return {**result, "texts": ["剩余敌人数", *result["texts"]],
            "scores": [score, *result["scores"]], "boxes": [box, *result["boxes"]]}


def split_counter_digits(pixels, result):
    """Find the actual diagonal slash, then isolate its aligned digit groups.

    On the observed chessboard domain, whole-line OCR reads 0/4 as 014 (or
    044 after thresholding). Never repair that string by guessing a slash.
    Instead require the heading, a thin descending white stroke, and digit
    components on both sides. Ambiguous geometry has no fallback result.
    """
    _, labels = counter_progress(result)
    if len(labels) != 1:
        return None
    heading = np.array(result["boxes"][labels[0]])
    top = int(np.ceil(heading[:, 1].max())) + 1
    if top >= pixels.shape[0]:
        return None
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    white = (hsv[:, :, 1] < 85) & (hsv[:, :, 2] > 185)
    pink = (hsv[:, :, 0] > 145) & (hsv[:, :, 0] < 177) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 120)
    mask = ((white | pink) * 255).astype(np.uint8)
    mask[:top] = 0
    _, components, stats, _ = cv2.connectedComponentsWithStats(mask)
    candidates = []
    for index, (x, y, width, height, area) in enumerate(stats[1:], 1):
        if not (12 <= height <= 42 and 3 <= width <= height * 0.65 and area >= 20):
            continue
        ys, xs = np.where((components == index) & white)
        if len(xs) < area * 0.9 or np.ptp(ys) < 10:
            continue
        slope, intercept = np.polyfit(ys, xs, 1)
        residual = np.mean(np.abs(xs - (slope * ys + intercept)))
        if not (-0.8 <= slope <= -0.18 and residual <= 1.25):
            continue
        digits = [
            (i, box)
            for i, box in enumerate(stats[1:], 1)
            if i != index
            and box[4] >= 25
            and box[2] >= 4
            and 0.6 * height <= box[3] <= 1.5 * height
            and abs(box[1] + box[3] / 2 - y - height / 2) <= height * 0.22
        ]
        left = [(i, b) for i, b in digits if b[0] + b[2] <= x]
        right = [(i, b) for i, b in digits if b[0] >= x + width]
        if not left or not right or len(left) > 3 or len(right) > 3:
            continue
        boxes = [b for _, b in left + [(index, stats[index])] + right]
        boxes.sort(key=lambda b: b[0])
        if any(b[0] - a[0] - a[2] > height for a, b in zip(boxes, boxes[1:])):
            continue
        crops = []
        for group in (left, right):
            ids = [i for i, _ in group]
            gx, gy = min(b[0] for _, b in group), min(b[1] for _, b in group)
            gr = max(b[0] + b[2] for _, b in group)
            gb = max(b[1] + b[3] for _, b in group)
            foreground = np.isin(components[gy:gb, gx:gr], ids).astype(np.uint8) * 255
            # Black glyphs on white padding yielded 0=.89021 and 4=.99908 on
            # the real failing crop; resizing the unseparated line did not.
            crop = cv2.copyMakeBorder(255 - foreground, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=255)
            crops.append(cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC))
        left_x, right_x = min(b[0] for b in boxes), max(b[0] + b[2] for b in boxes)
        top_y, bottom_y = min(b[1] for b in boxes), max(b[1] + b[3] for b in boxes)
        candidates.append(
            (crops, [[left_x, top_y], [right_x, top_y], [right_x, bottom_y], [left_x, bottom_y]])
        )
    return candidates[0] if len(candidates) == 1 else None


def normalized_digit_mask(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    foreground = gray < 128
    ys, xs = np.where(foreground)
    if len(xs) < 20:
        return None
    glyph = foreground[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    return cv2.resize(glyph.astype(np.uint8), (32, 48), interpolation=cv2.INTER_NEAREST), (
        glyph.shape[1] / glyph.shape[0]
    )


@lru_cache(maxsize=1)
def counter_digit_templates():
    """Use same-renderer digit samples from the captured counter tiles."""
    templates = []
    # The pink numerator and white denominator of 审判官's 1/1 have
    # different stroke widths. Keep the strict per-glyph match threshold.
    for sample in ("0", "0_surprise", "1", "1_white", "2", "2_dessert", "4", "6", "6_white", "7"):
        path = Path(__file__).resolve().parents[1] / "assets" / f"counter_digit_{sample}.png"
        if path.is_file():
            crop = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if crop is not None and (normalized := normalized_digit_mask(crop)):
                templates.append((sample.split("_")[0], *normalized))
    return templates


def match_counter_digit(crop):
    normalized = normalized_digit_mask(crop)
    if normalized is None:
        return None
    mask, aspect = normalized
    best_by_digit = {}
    for digit, template, reference_aspect in counter_digit_templates():
        if not 0.9 <= aspect / reference_aspect <= 1.1:
            continue
        intersection = np.count_nonzero(mask & template)
        union = np.count_nonzero(mask | template)
        best_by_digit[digit] = max(best_by_digit.get(digit, 0), intersection / max(1, union))
    matches = sorted(((score, digit) for digit, score in best_by_digit.items()), reverse=True)
    if not matches or matches[0][0] < 0.94:
        return None
    if len(matches) > 1 and matches[0][0] - matches[1][0] < 0.12:
        return None
    return matches[0][1], matches[0][0]


async def read_counter_pixels(pixels, read_pixels, record_failure=None):
    """One strict counter recognizer for entry checks and continuous observation."""
    record_failure = record_failure or (lambda *args: None)
    result = await read_pixels(pixels)
    progress, labels = counter_progress(result)
    if progress is not None:
        return result
    if not labels and len(counter_fractions(result)) == 1:
        recovered = await recover_counter_heading(pixels, result, read_pixels)
        if recovered is not None:
            return recovered
        record_failure(result, "counter_heading_unconfirmed")
        return result
    split = split_counter_digits(pixels, result)
    if split is None:
        record_failure(result, "slash_geometry_unconfirmed")
        return result
    crops, box = split
    numbers, scores, digit_ocr = [], [], []
    for crop in crops:
        matched = match_counter_digit(crop)
        if matched is not None:
            value, score = matched
            numbers.append(int(value))
            scores.append(score)
            continue
        recognized = await read_pixels(crop)
        digit_ocr.append(recognized)
        values = [
            (normalized_text(text), score)
            for text, score in zip(recognized["texts"], recognized["scores"])
            if score >= 0.85 and re.fullmatch(r"\d{1,3}", normalized_text(text))
        ]
        if len(values) != 1:
            record_failure(result, "digit_ocr_unconfirmed", digit_ocr)
            return result
        value, score = values[0]
        if value in {"2", "6", "7"}:
            record_failure(result, "digit_template_unconfirmed", digit_ocr)
            return result
        numbers.append(int(value))
        scores.append(score)
    if not 0 <= numbers[0] <= numbers[1] <= 100 or numbers[1] == 0:
        record_failure(result, "invalid_count_range", digit_ocr)
        return result
    return {
        **result,
        "texts": [*result["texts"], f"{numbers[0]}/{numbers[1]}"],
        "scores": [*result["scores"], min(scores)],
        "boxes": [*result["boxes"], box],
    }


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
        self.heading_visible = False
        self.error = self.outcome = self.progress = None
        self.request = asyncio.Event()
        self.tasks = []
        self.frames = self.ocr_calls = 0
        self.latencies = []
        self.first_at = self.last_at = None
        self.missing_since = None
        self.health_cache = None
        self.critical_task = self.critical_frame = self.critical_health = None
        self.zero_read = None
        self.next_critical_read = 0.
        self.critical_reads = self.critical_confirmed = 0
        self.ocr_task = None
        self.signals = SignalWatch()
        self.recognition_ms = []
        self.mechanic_adapter = None
        self.mechanic_reading = None
        self.mechanic_deadline = 0
        self.counter_failures = 0
        self.anchor_visible_at = 0.0
        self.counter_misses = 0
        self.last_detected_at = None

    def set_mechanic(self, adapter=None, deadline=0):
        self.mechanic_adapter = adapter
        self.mechanic_reading = None
        self.mechanic_deadline = deadline
        self.source.set_extra_regions(
            {**self.capture_regions, **(adapter.regions if adapter else {})}
        )

    def needs_reference(self):
        return not self.anchors and not self.heading_visible

    def input_allowed(self, tiles, visible):
        if self.heading_visible and self.hud and self.hud.active_slot and self.hud.health_ratio:
            return self.progress is None or self.progress[0] < self.progress[1]
        return visible and self.progress is not None and self.progress[0] < self.progress[1]

    async def start(self):
        self.tasks = [asyncio.create_task(self._produce()), asyncio.create_task(self._status())]

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.ocr_task is not None:
            await asyncio.gather(self.ocr_task, return_exceptions=True)
        if self.critical_task is not None:
            await asyncio.gather(self.critical_task, return_exceptions=True)
        await self.source.close()

    def check(self):
        if self.error:
            raise self.error
        for task in self.tasks:
            if task.done() and not task.cancelled() and task.exception():
                raise task.exception()

    def matches(self, tiles):
        self.heading_visible = domain_heading_visible(tiles.tile("counter"))
        if self.heading_visible and self.hud and self.hud.active_slot and self.hud.health_ratio:
            return True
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

    def refine_critical_health(self, tiles, reading):
        # 34/21918 HP on the Inquisitor renders less than one pixel of fill.
        # Never infer health from an empty bar. Read its number only when the
        # same known portrait also lacks its HP arc on consecutive frames.
        slot, now = reading.active_slot, tiles.captured_at
        if self.critical_task is not None and self.critical_task.done():
            self.critical_task.result()
            self.critical_task = None
        if (reading.health_ratio is not None or slot is None
                or reading.party_usable[slot - 1] is not False):
            self.zero_read = self.critical_frame = self.critical_health = None
            return reading
        if self.critical_frame is None or self.critical_frame[0] != slot:
            self.critical_frame = (slot, now)
            self.critical_health = None
            return reading
        if (self.critical_task is None and now >= self.next_critical_read
                and now - self.critical_frame[1] >= .08):
            self.next_critical_read = now + .8
            self.critical_task = asyncio.create_task(self._read_critical(tiles, self.critical_frame))
        if self.critical_health is not None:
            hp, maximum, at = self.critical_health
            if 0 < now - at <= .9:
                return replace(reading, hp=hp, hp_max=maximum)
        return reading

    async def _read_critical(self, tiles, key):
        self.ocr_calls += 1
        self.critical_reads += 1
        result = await asyncio.to_thread(self.game.vision.text, tiles.tile("health"))
        if key != self.critical_frame:
            return
        hits = text_hits(result, "health")
        hp, maximum = parse_health([hit for hit in hits if hit.score >= .9])
        # A cached zero must not count as independent evidence of a death.
        previous = self.zero_read
        self.zero_read = (key, maximum, tiles.captured_at) if hp == 0 else None
        if hp == 0 and not (
            previous and previous[:2] == (key, maximum) and previous[2] < tiles.captured_at
        ):
            return
        if hp is not None and 0 <= hp <= maximum * .03:
            self.critical_confirmed += 1
            self.critical_health = (hp, maximum, tiles.captured_at)

    async def _produce(self):
        next_guard, last_new = 0.0, time.monotonic()
        try:
            while True:
                start = time.monotonic()
                if start >= next_guard:
                    await self.game.site.require_identity(self.game.ctx.expected_uid)
                    self.game.combat_identity_at = time.monotonic()
                    next_guard = start + 1
                tiles = await self.source.capture()
                if tiles is not None:
                    self.latest = tiles
                    recognition_at = time.perf_counter()
                    reading = self.signals.update(tiles, observe_fast(tiles))
                    reading = self.refine_critical_health(tiles, reading)
                    if self.mechanic_adapter:
                        self.mechanic_reading = self.mechanic_adapter.observe(tiles, reading)
                    if reading.health_approximate and self.health_cache:
                        slot, hp, maximum, at = self.health_cache
                        if slot == reading.active_slot and start - at < 1.5:
                            reading = replace(reading, hp=hp, hp_max=maximum)
                    self.hud = reading
                    visible = self.matches(tiles)
                    if visible:
                        self.anchor_visible_at = start
                    if self.gate and not visible or self.needs_reference():
                        self.request.set()
                    grace = self.gate and not visible and (start - self.anchor_visible_at) < 0.35
                    self.gate = self.input_allowed(tiles, visible or grace)
                    self.last_detected_at = time.monotonic()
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
        result = await self.read_pixels(tiles.tile(name))
        return result, text_hits(result, name)

    async def read_pixels(self, pixels):
        self.ocr_calls += 1
        self.ocr_task = asyncio.create_task(asyncio.to_thread(self.game.vision.text, pixels))
        result = await asyncio.shield(self.ocr_task)
        return result

    async def read_counter(self, tiles):
        return await read_counter_pixels(
            tiles.tile("counter"),
            self.read_pixels,
            lambda result, reason, digits=None: self.record_counter_failure(
                tiles, result, reason, digits
            ),
        )

    def record_counter_failure(self, tiles, result, reason, digit_ocr=None):
        """Keep two failed observations, using the exact OCR frame without recapture."""
        ctx = getattr(self.game, "ctx", None)
        diagnostic = getattr(ctx, "diagnostics", None)
        if diagnostic is not None and not diagnostic.get("screenshots"):
            return
        if not getattr(ctx, "artifact_dir", None) or not getattr(ctx, "run_id", None):
            return
        self.counter_failures += 1
        snapshot = {
            "frame_id": tiles.frame_id,
            "captured_at": tiles.captured_at,
            "source": tiles.source,
            "failure_index": self.counter_failures,
            "reason": reason,
            "counter_ocr": result,
            "digit_ocr": digit_ocr or [],
        }
        ok, png = cv2.imencode(".png", tiles.tile("counter"))
        if not ok:
            return
        slots = ("first", "last") if self.counter_failures == 1 else ("last",)
        try:
            for slot in slots:
                prefix = ctx.artifact_dir / f"{ctx.run_id}_counter_unreadable_{slot}"
                prefix.with_suffix(".png").write_bytes(png.tobytes())
                prefix.with_suffix(".json").write_text(
                    json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except OSError:
            # Diagnostic storage must not change combat input or outcome decisions.
            pass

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
                # The number is optional telemetry on an independently identified
                # domain HUD. Avoid the expensive digit-by-digit fallback there.
                if self.heading_visible and self.hud and self.hud.active_slot and self.hud.health_ratio:
                    result = await self.read_pixels(tiles.tile("counter"))
                else:
                    result = await self.read_counter(tiles)
                progress, anchors_at = counter_progress(result)
                heading_only = (progress is None and domain_heading_visible(tiles.tile("counter"))
                        and self.hud and self.hud.active_slot and self.hud.health_ratio
                        and (self.progress is None or self.progress[0] < self.progress[1]))
                if not heading_only and progress is None and self.anchors and self.progress and self.progress[0] < self.progress[1] and (time.monotonic() - self.anchor_visible_at) < 0.75 and self.counter_misses < 1:
                    self.counter_misses += 1
                    await asyncio.sleep(0.12)
                    continue
                self.counter_misses = 0
                if progress is None and self.progress and self.progress[0] == self.progress[1]:
                    progress = self.progress
                self.progress = progress
                if progress is not None and progress[0] < progress[1]:
                    mask = white_mask(tiles.tile("counter"))
                    anchors = []
                    for i in set(anchors_at):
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
                    if heading_only:
                        # Unknown digits are never an outcome. The producer checks the
                        # objective heading, active character and HP on every new frame.
                        self.missing_since = None
                        await asyncio.sleep(.3)
                        continue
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
                    if hp is not None and hp > 0:
                        observed = observe_fast(tiles)
                        self.health_cache = (observed.active_slot, hp, maximum, tiles.captured_at)
                # Limit OCR under an ambiguous overlay, even if many new frames arrive.
                await asyncio.sleep(0.3)
        except Exception as error:
            self.error = error
