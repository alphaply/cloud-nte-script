"""Continuous ordinary movement with short observation leases and local speed estimates."""

import asyncio
import math
import time
from contextlib import suppress
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.game.common.minimap import MINIMAP_CENTER, MINIMAP_ROI, MINIMAP_SCALE
from cloud_nte.runtime.browser import TaskError


@dataclass(frozen=True)
class HoldResult:
    status: str  # "matched" | "stalled" | "timeout"
    value: object = None
    moved: float = 0.0
    frame: object = None


def _motion_sample(frame):
    pixels = getattr(frame, "pixels", None)
    if pixels is None or not hasattr(pixels, "shape") or len(pixels.shape) < 2:
        return None
    h, w = pixels.shape[:2]
    if h < 16 or w < 16:
        return None
    crop = pixels[round(h * 0.25) : round(h * 0.75), round(w * 0.25) : round(w * 0.75)]
    if crop.size == 0:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    return cv2.resize(gray, (56, 32), interpolation=cv2.INTER_AREA)


async def hold_forward_until(
    game,
    probe,
    *,
    key: str = "w",
    max_seconds: float = 6.0,
    lease_seconds: float = 0.65,
    poll_seconds: float = 0.12,
    stall_limit: int = 4,
    guard=None,
    check_initial: bool = True,
) -> HoldResult:
    """Hold a movement key continuously until `probe` matches, motion stalls, or bounded timeout."""
    controls = game.browser.input
    checkpoint = getattr(game, "checkpoint", None)
    last_frame = None
    if check_initial:
        if checkpoint is not None:
            await checkpoint()
        last_frame = await game.frame(fresh=True)
        match = await probe(last_frame)
        if match is not None:
            return HoldResult("matched", value=match, moved=0.0, frame=last_frame)

    deadline = time.monotonic() + max(1.0, max_seconds * 5)
    prev_sample = _motion_sample(last_frame)
    stalled = 0
    async with DirectionHold(controls, key) as hold:
        while hold.moved < max_seconds and time.monotonic() < deadline:
            if checkpoint is not None:
                await checkpoint()
            lease = min(lease_seconds, max(0.06, max_seconds - hold.moved))
            await hold.renew(lease)
            await asyncio.sleep(min(poll_seconds, lease))
            if guard is not None:
                await guard(hold)
            last_frame = await game.frame(fresh=True)
            game.current = last_frame
            match = await probe(last_frame)
            if match is not None:
                await hold.stop()
                return HoldResult("matched", value=match, moved=hold.moved, frame=last_frame)
            sample = _motion_sample(last_frame)
            if sample is not None and prev_sample is not None:
                if float(np.mean(cv2.absdiff(sample, prev_sample))) < 2.2:
                    stalled += 1
                    if stalled >= stall_limit:
                        await hold.stop()
                        return HoldResult("stalled", moved=hold.moved, frame=last_frame)
                else:
                    stalled = 0
            if sample is not None:
                prev_sample = sample
    return HoldResult("timeout", moved=max_seconds, frame=last_frame)


class DirectionHold:
    """A stalled recognizer cannot leave the direction key held indefinitely."""

    def __init__(self, controls, key):
        if key not in {"w", "a", "s", "d"}:
            raise ValueError("移动只支持普通方向键")
        self.controls, self.key = controls, key
        self.held = False
        self.deadline = 0.0
        self.started = 0.0
        self.released_at = 0.0
        self.seconds = 0.0
        self.lock = asyncio.Lock()

    async def __aenter__(self):
        self.watchdog = asyncio.create_task(self.watch())
        return self

    async def renew(self, seconds):
        async with self.lock:
            self.deadline = time.monotonic() + max(0.05, min(seconds, 1.25))
            if not self.held:
                # Mark held before dispatch so cancellation also releases uncertain input.
                self.held = True
                self.started = time.monotonic()
                await self.controls.key_down(self.key)

    @property
    def moved(self):
        return self.seconds + (time.monotonic() - self.started if self.held else 0)

    async def stop(self):
        async with self.lock:
            if self.held:
                await self.controls.key_up(self.key)
                self.released_at = time.monotonic()
                self.seconds += self.released_at - self.started
                self.held = False

    async def watch(self):
        while True:
            if self.held and time.monotonic() >= self.deadline:
                await self.stop()
            await asyncio.sleep(0.025)

    async def __aexit__(self, *_):
        # The watchdog may already be sending key_up. Wait for that dispatch
        # under the same lock before cancelling it; otherwise cancellation can
        # interrupt the release and leave the physical key down.
        try:
            await asyncio.shield(self.stop())
        finally:
            self.watchdog.cancel()
            with suppress(asyncio.CancelledError):
                await self.watchdog


class SpeedEstimate:
    """Discard teleport jumps; adapt again on every route/camera/character change."""

    def __init__(self):
        self.speed = None

    def observe(self, previous, current, seconds):
        displacement = math.dist(previous, current)
        if seconds >= 0.05 and 0.5 <= displacement <= 80:
            sample = displacement / seconds
            if sample <= 160:
                self.speed = sample if self.speed is None else 0.6 * self.speed + 0.4 * sample

    def lease(self, distance, fine_seconds=0.2):
        # Before calibration use a short probe. Later guard against acceleration
        # and network delay instead of assuming a fixed character walking speed.
        if self.speed is None:
            return 0.35
        return max(
            0.06,
            min(1.0, distance / max(8, self.speed * 1.8), fine_seconds if distance < 5 else 1.0),
        )


async def walk_landmark(
    game,
    marker,
    bounds,
    key,
    *,
    motion_limit=35,
    missing_limit=12,
    route_label="路线",
    arrival_radius=76,
    arrival_tolerance=0,
    fine_distance=0,
    fine_step_seconds=0.2,
):
    from cloud_nte.game.modules.daily.fountain import in_box

    game.ctx.log(f"{route_label}：持续前进并核对地标")
    deadline = time.monotonic() + max(60, motion_limit * 5)
    speed = SpeedEstimate()
    previous, last_moved = None, 0.0
    stagnant = missing = 0.0
    had_marker = False
    next_hud = 0.0
    async with DirectionHold(game.browser.input, key) as hold:
        while hold.moved < motion_limit and time.monotonic() < deadline:
            try:
                async with asyncio.timeout(1.5):
                    hits = await game.markers(marker, MINIMAP_ROI, fresh=True)
            except TimeoutError as exc:
                raise TaskError("route_frame_timeout", "移动画面读取超时，已释放方向键") from exc
            moved = hold.moved
            delta = max(0, moved - last_moved)
            last_moved = moved
            hit = max(hits, key=lambda item: item.score) if len(hits) == 1 else None
            if hit:
                had_marker = True
                position = (hit.x * 1920, hit.y * 1080)
                reached = in_box(hit, bounds, tolerance=arrival_tolerance)
                if reached and marker == "minimap_fountain":
                    reached = math.dist(position, MINIMAP_CENTER) <= arrival_radius * MINIMAP_SCALE
                if reached:
                    await hold.stop()
                    game.ctx.log(f"{route_label}：到达地标，移动 {hold.moved:.1f} 秒")
                    await game.capture_evidence(f"route_{marker}_{key}_{bounds[0]}")
                    return
                if previous:
                    distance = math.dist(position, previous)
                    stagnant = stagnant + delta if distance < 1.5 else 0
                    speed.observe(previous, position, delta)
                    if distance >= 1.5:
                        previous = position
                    if stagnant >= 3:
                        raise TaskError("route_stalled", "地标位置没有进展，已停止移动")
                else:
                    previous = position
                missing = 0
                x1, y1, x2, y2 = bounds
                distance = math.hypot(
                    max(x1 - position[0], 0, position[0] - x2),
                    max(y1 - position[1], 0, position[1] - y2),
                )
                lease = speed.lease(distance, fine_step_seconds)
                if fine_distance and distance <= fine_distance:
                    lease = min(lease, fine_step_seconds)
            else:
                if had_marker or len(hits) > 1:
                    await hold.stop()
                    raise TaskError("route_landmark_missing", "途中地标丢失或不唯一，已停止移动")
                missing += delta
                if missing >= missing_limit:
                    await hold.stop()
                    raise TaskError("route_landmark_missing", "未在有限前进距离内确认地标")
                lease = 0.65
            if time.monotonic() >= next_hud and (moved == 0 or (not hit and missing >= 4.0)):
                # HUD OCR may be slower than landmark matching; remain stationary.
                await hold.stop()
                if not await game.map_ready():
                    if await game.dismiss_reward():
                        continue
                    try:
                        await game.wait_map(timeout=3)
                    except TaskError as exc:
                        raise TaskError("unexpected_game_page", "移动时离开大世界，已停止") from exc
                    continue
                next_hud = time.monotonic() + 8.0
            await hold.renew(min(lease, motion_limit - hold.moved))
            await asyncio.sleep(min(0.15, lease))
            game.current = None
    raise TaskError("route_timeout", "路线达到移动上限，已释放方向键")


async def align_landmark(game, marker, target, *, tolerance=1.5, motion_limit=10):
    """Two measured axes correct lateral drift at a door; no fixed character speed."""

    async def position():
        hits = await game.markers(marker, MINIMAP_ROI, fresh=True)
        if len(hits) != 1:
            raise TaskError("route_landmark_missing", "精细对位时地标不唯一，停止移动")
        return hits[0].x * 1920, hits[0].y * 1080

    vectors, moved = {}, 0.0
    deadline = time.monotonic() + 75
    current = await position()
    if math.dist(current, target) <= tolerance:
        await asyncio.sleep(0.2)
        current = await position()
        if math.dist(current, target) <= tolerance:
            return
    for key, inverse in (("d", "a"), ("w", "s")):
        for probe, sign in ((key, 1), (inverse, -1)):
            duration = min(0.4, motion_limit - moved)
            if duration < 0.05 or time.monotonic() >= deadline:
                raise TaskError("route_timeout", "精细对位达到上限，停止移动")
            if not await game.map_ready():
                raise TaskError("unexpected_game_page", "对位时离开大世界")
            await game.browser.input.hold(probe, duration)
            moved += duration
            await asyncio.sleep(0.3)
            after = await position()
            vector = tuple((b - a) * sign / duration for a, b in zip(current, after))
            current = after
            if math.hypot(*vector) >= 2:
                vectors[key] = vector
                vectors[inverse] = tuple(-v for v in vector)
                break
        else:
            raise TaskError("route_stalled", "精细对位无法测出移动轴，停止顶墙")
    a, b = vectors["d"], vectors["w"]
    if abs(a[0] * b[1] - a[1] * b[0]) / (math.hypot(*a) * math.hypot(*b)) < 0.4:
        raise TaskError("route_heading_unconfirmed", "两个移动方向无法可靠区分")
    stagnant = 0
    while moved < motion_limit and time.monotonic() < deadline:
        if math.dist(current, target) <= tolerance:
            await asyncio.sleep(0.2)
            current = await position()
            if math.dist(current, target) <= tolerance:
                game.ctx.log("已按实际移动方向完成门口对位")
                return
        if not await game.map_ready():
            raise TaskError("unexpected_game_page", "对位时离开大世界")
        delta = tuple(t - p for t, p in zip(target, current))
        key = max(
            vectors,
            key=lambda k: sum(d * v for d, v in zip(delta, vectors[k])) / math.hypot(*vectors[k]),
        )
        vector = vectors[key]
        duration = max(
            0.06,
            min(0.35, 0.7 * sum(d * v for d, v in zip(delta, vector)) / sum(v * v for v in vector)),
        )
        duration = min(duration, motion_limit - moved)
        await game.browser.input.hold(key, duration)
        moved += duration
        await asyncio.sleep(0.25)
        after = await position()
        displacement = math.dist(current, after)
        stagnant = stagnant + 1 if displacement < 0.5 else 0
        if stagnant >= 4:
            raise TaskError("route_stalled", "门口对位没有进展，停止移动")
        current = after
    raise TaskError("route_timeout", "精细对位达到上限，停止移动")
