"""Follow a visible navigation line on foot. The model chooses the route and checks arrival."""

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
from pydantic import Field

from cloud_nte.game.agent.calibration import CameraCalibration
from cloud_nte.game.agent.minimap import (
    RADIUS,
    TILE_REGION,
    Marker,
    camera_heading,
    clock_label,
    facing_hint,
    player_heading,
    relative,
    task_marker,
    tile_for,
)
from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import FrameWatchdog, check_notice
from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.common.visual import VisualGame

from .registry import Preview, RiskLevel, ToolResult, ToolSpec
from .sequence import sweep

_Y, _X = np.ogrid[-RADIUS:RADIUS, -RADIUS:RADIUS]
_DISTANCE = np.hypot(_X, _Y)
_ROADS = (_DISTANCE > 50) & (_DISTANCE < 107)


class Route(Parameters):
    duration_ms: int = Field(default=12000, ge=1000, le=20000)
    sprint: bool = True
    guide: Literal["line", "marker"] = Field(
        default="line",
        description="line 沿黄蓝路线。marker 仅用于同层、直通、没有路线的开阔地，跟随金色任务圆点",
    )


@dataclass
class Track:
    tile: np.ndarray
    heading: float
    course: float
    color: str
    camera: float | None = None
    marker: Marker | None = None


def track(pixels, guide="line") -> Track | None:
    """Only turn towards a marker on explicit request, never when a line ends."""
    return track_tile(tile_for(pixels), guide)


def track_tile(tile, guide):
    heading = player_heading(tile)
    if heading is None:
        return None
    if guide == "marker":
        marker = task_marker(tile)
        if not marker or marker.above or marker.rim:
            return None
        return Track(tile, heading, marker.bearing, "金色圆点", camera_heading(tile), marker)
    return line_track(tile, heading)


def line_track(tile, heading):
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
    return Track(tile, heading, course, color, camera_heading(tile))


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
        dx, dy = cols[ahead] - RADIUS, rows[ahead] - RADIUS
        if math.hypot(dx.std(), dy.std()) > 14:
            # From a plaza both sides of the same bend can fall at the
            # lookahead radius. Join the road first, not their midpoint.
            if nearest < 24:
                continue
            join = distance <= nearest + 6
            dx, dy = cols[join] - RADIUS, rows[join] - RADIUS
            if len(dx) < 12 or math.hypot(dx.std(), dy.std()) > 14:
                continue
        yield math.atan2(float(dx.mean()), -float(dy.mean()))


def navigation_brief(pixels, previous=None):
    """One current-frame readout. Do not accumulate bearings across turns or new goals."""
    if pixels.shape[1] < 640 or abs(pixels.shape[1] / pixels.shape[0] - 16 / 9) > 0.04:
        return ""
    tile = tile_for(pixels)
    heading = player_heading(tile)
    if heading is None:
        return ""
    line = line_track(tile, heading)
    camera = line.camera if line else camera_heading(tile)
    marker = task_marker(tile)
    labels = ["角色三角 " + clock_label(heading)]
    if camera is not None:
        labels.append("镜头 " + clock_label(camera))
    if line:
        labels.append(line.color + " " + clock_label(line.course))
    if marker:
        labels.append("任务圆点 " + clock_label(marker.bearing))
        if marker.above:
            labels.append("上方有白色提示，核对楼层")
        if marker.rim:
            labels.append("圆点贴边")
        elif previous is not None and previous.shape == pixels.shape:
            before = tile_for(previous)
            old = task_marker(before) if player_heading(before) is not None else None
            if old and not old.rim and old.above == marker.above:
                change = marker.radius - old.radius
                if 2 <= abs(change) < 60:
                    labels.append("圆点比上步更远" if change > 0 else "圆点比上步更近")
    # The first leg of a route can lead away from the final objective.
    if camera is not None and (line or marker):
        label, bearing = (line.color, line.course) if line else ("圆点", marker.bearing)
        labels.append(label + "在" + facing_hint(bearing, camera))
    return " · ".join(labels)


def motion(old, new):
    changes = cv2.absdiff(old, new)
    return np.mean(changes.max(axis=2)[_ROADS] > 18) > 0.075


def steering(sample, calibration):
    facing = sample.camera if sample.camera is not None else sample.heading
    error = relative(sample.course, facing)
    if abs(error) > 100:
        return None
    if abs(error) < 6:
        return 0
    return round(max(-92, min(92, error * calibration.px_per_deg_yaw * 0.33)))


async def preview_route(ctx, args):
    sample = track(ctx.hud.frame.pixels, args.guide)
    if not sample:
        reason = (
            "只在同层、金色圆点清晰且未贴边时直行，先看任务距离和通路"
            if args.guide == "marker" else "小地图没有清晰路线，按可见地面改用 move_direction"
        )
        return Preview(error=reason + "，未移动")
    if sample.marker and sample.marker.radius <= 18:
        return Preview(error="圆点已靠近，请看交互提示或微调位置，未移动")
    return Preview()


class RouteReader:
    """Use native video tiles between fresh, checked game frames on the live browser."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.source = None
        self.checked = time.monotonic()
        self.reads = self.tile_reads = 0
        if isinstance(ctx.game, VisualGame):
            self.source = VideoTileSource(ctx.game, capture_key="__cloudNteAgentRoute")
            self.source.set_extra_regions({"map": TILE_REGION}, include_combat=False)

    async def read(self, guide, *, full=False):
        async with asyncio.timeout(1.5):
            source = self.source
            if not full and source and not source.fallback and time.monotonic() - self.checked < 0.8:
                async with asyncio.timeout(0.45):
                    while True:
                        capture = await source.capture()
                        if source.fallback:
                            break
                        if capture and time.monotonic() - capture.captured_at < 0.35:
                            self.tile_reads += 1
                            return track_tile(capture.tile("map"), guide)
                        await asyncio.sleep(0.025)
            frame = await self.ctx.next_frame()
            if frame.stale or frame.pixels.shape != self.ctx.hud.frame.pixels.shape:
                return None
            self.reads += 1
            if full or time.monotonic() - self.checked >= 0.8:
                await check_notice(self.ctx.game)
                self.checked = time.monotonic()
            return track(frame.pixels, guide)

    async def close(self):
        if self.source:
            await self.source.close()


async def follow_route(ctx, args, preview):
    """One key hold for a whole segment. Neither interact nor declare arrival."""
    io = ctx.game.browser.input
    guard = FrameWatchdog(ctx)
    calibration = CameraCalibration.load(getattr(ctx.control, "data_dir", None))
    sample = track(ctx.hud.frame.pixels, args.guide)
    if sample is None:
        return ToolResult(False, "小地图路线不明确，未移动")
    color = sample.color
    reader = RouteReader(ctx)
    turns = 0
    reason = "路段时间已到"
    interrupted = False
    start = time.monotonic()
    walking = None
    try:
        async with asyncio.timeout(args.duration_ms / 1000):
            # A stationary avatar can face away from the camera. If the line
            # starts behind us, align by the visible cone before touching W.
            if sample.camera is not None and abs(offset := relative(sample.course, sample.camera)) > 60:
                await sweep(io, round(offset * calibration.px_per_deg_yaw), 0, abs(offset) / 130)
                turns += 1
                await asyncio.sleep(0.15)
                sample = await reader.read(args.guide, full=True)
                guard.check_control()
                if (
                    not sample or sample.color != color or sample.camera is None
                    or abs(relative(sample.course, sample.camera)) > 60
                    or sample.marker and sample.marker.radius <= 18
                ):
                    return ToolResult(
                        True, "已转镜头，未按 W，请看新图核对方向和通路",
                        dict(turns=turns, stopped_reason="转向后需核对通路"), mutated=True,
                    )
            baseline = sample
            closest = sample.marker.radius if sample.marker else None
            sprint = args.sprint and (closest is None or closest > 40)
            if sprint:
                await io.key_down("Shift")
            await io.key_down("w")
            last_move = last_progress = walking = time.monotonic()
            # Use the body heading only after the first forward stride.
            await asyncio.sleep(0.28)
            while True:
                guard.check_control()
                tick = time.monotonic()
                sample = await reader.read(args.guide)
                guard.check_control()
                if sample is None or sample.color != color:
                    reason = f"{color}结束或引导不清晰"
                    break
                if sample.marker:
                    radius = sample.marker.radius
                    if radius <= 18:
                        reason = "已接近圆点，请核对实际距离、楼层和交互提示"
                        break
                    if radius > closest + 3:
                        interrupted = True
                        reason = "圆点正在远离，请检查通路"
                        break
                    closest = min(closest, radius)
                    if sprint and radius < 35:
                        await io.key_up("Shift")
                        sprint = False
                if tick - last_move >= 1.6:
                    blocked = (
                        baseline.marker.radius - radius < 1.5
                        if sample.marker else not motion(baseline.tile, sample.tile)
                    )
                    if blocked:
                        interrupted = True
                        reason = "小地图没有明显位移，可能被挡住"
                        break
                    baseline, last_move = sample, tick
                turn = steering(sample, calibration)
                if turn is None:
                    interrupted = True
                    reason = "路线转到身后，需要看图调整方向"
                    break
                if turn:
                    # Spread each correction over several input events instead
                    # of jumping the camera once per observation.
                    await sweep(io, turn, 0, 0.09)
                    turns += 1
                if tick - last_progress >= 4 and ctx.on_progress:
                    ctx.on_progress(f"正在沿{color}跑，已持续 {tick - walking:.1f} 秒，转向 {turns} 次。")
                    last_progress = tick
                await asyncio.sleep(max(0, tick + 0.12 - time.monotonic()))
    except TimeoutError:
        if time.monotonic() - start + 0.01 < args.duration_ms / 1000:
            interrupted = True
            reason = "新画面未及时返回"
    finally:
        await io.release()
        end = time.monotonic()
        await reader.close()
    elapsed = round((end - walking) * 1000) if walking else 0
    # A normal segment end is a checkpoint. Recording it as a failed call
    # discourages the model from using the same tool on the next stretch.
    data = dict(duration_ms=elapsed, reads=reader.reads + reader.tile_reads,
                tile_reads=reader.tile_reads, turns=turns)
    data["stopped_reason" if interrupted else "status"] = reason
    return ToolResult(
        True,
        f"沿{color}按住前进 {elapsed / 1000:.1f} 秒，转向 {turns} 次。{reason}，已松键。请核对新画面和距离。",
        data,
        mutated=True,
    )


def register(registry):
    registry.register(
        ToolSpec(
            "follow_route", "L2",
            "连续跑步首选，按住 W 并按小地图转弯。默认跟黄线或蓝线，直通空地可选 marker 跟任务圆点。接近、受阻或失去引导就松键，不交互",
            Route, follow_route, RiskLevel.MODERATE, True, ("world", "visual"), preview_route,
        )
    )
