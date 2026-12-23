"""Follow a visible navigation line on foot. The model chooses the route and checks arrival."""

import asyncio
import math
import time
from dataclasses import dataclass

import cv2
import numpy as np
from pydantic import Field

from cloud_nte.game.agent.calibration import CameraCalibration
from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import FrameWatchdog, check_notice
from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER

from .registry import Preview, RiskLevel, ToolResult, ToolSpec

_RADIUS = 120
_Y, _X = np.ogrid[-_RADIUS:_RADIUS, -_RADIUS:_RADIUS]
_DISTANCE = np.hypot(_X, _Y)
_ROADS = (_DISTANCE > 50) & (_DISTANCE < 107)


class Route(Parameters):
    duration_ms: int = Field(default=12000, ge=1000, le=20000)
    sprint: bool = True


@dataclass
class Track:
    tile: np.ndarray
    heading: float
    course: float
    color: str


def track(pixels) -> Track | None:
    """Read the arrow and a short lookahead on the nearest connected navigation line."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    height, width = pixels.shape[:2]
    x, y = MINIMAP_ARROW_CENTER
    left, right = (round(v * width / 1920) for v in (x - _RADIUS, x + _RADIUS))
    top, bottom = (round(v * height / 1080) for v in (y - _RADIUS, y + _RADIUS))
    tile = pixels[top:bottom, left:right]
    if tile.shape[:2] != (240, 240):
        tile = cv2.resize(tile, (240, 240))
    heading = arrow(tile, (_RADIUS, _RADIUS))
    if heading is None:
        return None

    b, g, r = cv2.split(tile.astype(np.int16))
    blue = (
        (b > 150) & (g > 112) & (b - r > 78) & (g - r > 66) & (b - g < 110)
        & (b >= g - 4)
    )
    yellow = (
        (r > 158) & (g > 134) & (r - b > 95) & (g - b > 86)
        & (r - g < 62) & (g - r < 22)
    )
    candidates = [
        (course, name)
        for name, mask in (("蓝线", blue), ("黄线", yellow))
        for course in courses(mask)
    ]
    if not candidates:
        return None
    course, color = candidates[0]
    # A compass glyph may split a straight road in two. Only join aligned
    # fragments of one color. Two distinct directions require a new decision.
    if any(
        other != color or math.cos(angle - course) < math.cos(math.radians(9))
        for angle, other in candidates[1:]
    ):
        return None
    return Track(tile, heading, course, color)


def courses(mask):
    # A map icon, compass or route glow can interrupt the line briefly.
    mask = mask & (_DISTANCE > 15) & (_DISTANCE < 112)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    for label in range(1, count):
        _, _, w, h, area = stats[label]
        if max(w, h) < 22 or area < 125:
            continue
        rows, cols = np.where(labels == label)
        distance = _DISTANCE[rows, cols]
        nearest = distance.min()
        if nearest > 58 or distance.max() - nearest < 20:
            continue
        # Aim a little past the nearest point, so that we turn into a bend
        # without following every edge pixel or racing across the next block.
        ahead = (distance >= nearest + 12) & (distance <= nearest + 25)
        if ahead.sum() < 22:
            continue
        dx, dy = cols[ahead] - _RADIUS, rows[ahead] - _RADIUS
        if math.hypot(dx.std(), dy.std()) > 14:
            # From a plaza both sides of the same bend can fall at the
            # lookahead radius. Join the road first, not their midpoint.
            if nearest < 24:
                continue
            join = distance <= nearest + 6
            dx, dy = cols[join] - _RADIUS, rows[join] - _RADIUS
            if len(dx) < 12 or math.hypot(dx.std(), dy.std()) > 14:
                continue
        yield math.atan2(float(dx.mean()), -float(dy.mean()))


def motion(old, new):
    changes = cv2.absdiff(old, new)
    return np.mean(changes.max(axis=2)[_ROADS] > 18) > 0.075


def steering(sample, calibration):
    error = math.degrees(sample.course - sample.heading)
    error = (error + 180) % 360 - 180
    if abs(error) > 100:
        return None
    if abs(error) < 6:
        return 0
    return round(max(-92, min(92, error * calibration.px_per_deg_yaw * 0.33)))


async def preview_route(ctx, args):
    if not track(ctx.hud.frame.pixels):
        return Preview(error="小地图没有唯一清晰的黄线或蓝线与角色箭头，未移动。请看全图，改用短距离移动或地图")
    return Preview()


async def follow_route(ctx, args, preview):
    """Keep forward held while adjusting yaw. Never interact or declare arrival."""
    io = ctx.game.browser.input
    guard = FrameWatchdog(ctx)
    calibration = CameraCalibration.load(getattr(ctx.control, "data_dir", None))
    sample = track(ctx.hud.frame.pixels)
    if sample is None:
        return ToolResult(False, "小地图路线不明确，未移动")
    color = sample.color
    baseline = sample.tile
    reads = turns = 0
    reason = "路段时间已到"
    start = time.monotonic()
    last_move = last_notice = last_progress = start
    try:
        if args.sprint:
            await io.key_down("Shift")
        await io.key_down("w")
        start = time.monotonic()
        # A stationary arrow may face away from the camera after a turn.
        # Only use it for steering after the first forward stride.
        async with asyncio.timeout(args.duration_ms / 1000):
            await asyncio.sleep(0.32)
            while True:
                guard.check_control()
                tick = time.monotonic()
                async with asyncio.timeout(1.5):
                    frame = await ctx.next_frame()
                    if frame.stale or frame.pixels.shape != ctx.hud.frame.pixels.shape:
                        reason = "画面失效或尺寸改变"
                        break
                    sample = track(frame.pixels)
                    reads += 1
                    if sample is None or sample.color != color:
                        reason = f"{color}结束或箭头不清晰"
                        break
                    if tick - last_notice > 1:
                        await check_notice(ctx.game)
                        last_notice = time.monotonic()
                guard.check_control()
                if tick - last_move >= 1.6:
                    if not motion(baseline, sample.tile):
                        reason = "小地图没有明显位移，可能被挡住"
                        break
                    baseline, last_move = sample.tile, tick
                turn = steering(sample, calibration)
                if turn is None:
                    reason = "路线转到身后，需要看图调整方向"
                    break
                if turn:
                    await io.move_relative(turn, 0)
                    turns += 1
                if tick - last_progress >= 4 and ctx.on_progress:
                    ctx.on_progress(f"正在沿{color}跑，已持续 {tick - start:.1f} 秒，转向 {turns} 次。")
                    last_progress = tick
                await asyncio.sleep(max(0, tick + 0.16 - time.monotonic()))
    except TimeoutError:
        if time.monotonic() - start + 0.01 < args.duration_ms / 1000:
            reason = "新画面未及时返回"
    finally:
        await io.release()
    elapsed = round((time.monotonic() - start) * 1000)
    return ToolResult(
        True,
        f"沿{color}按住前进 {elapsed / 1000:.1f} 秒，转向 {turns} 次。{reason}，已松键。请核对新画面和距离。",
        dict(duration_ms=elapsed, reads=reads, turns=turns, stopped_reason=reason),
        mutated=True,
    )


def register(registry):
    registry.register(
        ToolSpec(
            "follow_route", "L2",
            "沿小地图剧情黄线或追踪蓝线跑步并自动转弯。先面对可走道路。丢线或受阻会松键，不会交互",
            Route, follow_route, RiskLevel.MODERATE, True, ("world", "visual"), preview_route,
        )
    )
