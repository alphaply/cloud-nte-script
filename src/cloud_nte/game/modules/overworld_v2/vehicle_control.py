"""Vehicle pose, map registration and bounded driving inputs."""

from __future__ import annotations

import asyncio
import math
import time

import cv2

from cloud_nte.game.modules.overworld.overworld_navigation import map_zoom_controls, reference
from cloud_nte.runtime.browser import TaskError
from .routes import GATE, INNER_FORK, Point, RouteLeg, angle_diff_deg, bearing_deg, distance, segment_progress
from .vision import (
    centered_road_map_fix, cruiser_speed_band, detect_vehicle_hud, police_driver_meter,
    south_gate_map_fix, south_gate_marker_below_arrow, stopped_police_meter, vehicle_landmark_fix,
    vehicle_minimap_fix, vehicle_minimap_step,
)


async def _capture_failure_evidence(game, label: str) -> str | None:
    capture = getattr(game, "capture_evidence", None)
    if not callable(capture):
        return None
    try:
        return await capture(label, fresh=True, required=True)
    except TypeError:
        try:
            return await capture(label)
        except Exception:
            return None
    except Exception:
        return None


async def safe_abort(
    game,
    code: str,
    message: str,
    *,
    evidence_label: str = "overworld_v2_blocked",
    leg: RouteLeg | None = None,
    waypoint_index: int | None = None,
    position: Point | None = None,
    state: dict | None = None,
) -> None:
    """Immediately release all inputs, capture diagnostic evidence, and raise TaskError."""
    input_ctl = getattr(getattr(game, "browser", None), "input", None)
    if input_ctl is not None:
        await input_ctl.release()
    evidence = await _capture_failure_evidence(game, evidence_label)
    details = {
        "leg_index": leg.index if leg else None,
        "leg_name": f"{leg.from_name}->{leg.to_name}" if leg else None,
        "terrain": leg.terrain if leg else None,
        "waypoint_index": waypoint_index,
        "position": list(position) if position is not None else None,
        "evidence": evidence,
        "state": state or {},
    }
    raise TaskError(code, message, details=details)


async def vehicle_map_fix(game):
    """Read the north-up map with the vehicle stationary. Close only the verified map."""
    from cloud_nte.game.modules.overworld.overworld_patrol import camp_fix

    await game.press("m", settle=.5)
    first = reference(await game.frame(fresh=True))
    if not map_zoom_controls(first) and stopped_police_meter(first):
        await asyncio.sleep(.18)
        first = reference(await game.frame(fresh=True))
        if not map_zoom_controls(first) and stopped_police_meter(first):
            game.ctx.log("大地图未打开，仪表仍为零速，重发一次 M")
            await game.press("m", settle=.65)
            first = reference(await game.frame(fresh=True))
    registered = centered_road_map_fix(first)
    if registered is None and not map_zoom_controls(first):
        await game.wait_text("都市闲趣", (.03,.84,.18,.15), contains=True, timeout=3)
    try:
        await game.tap(.05, .369, settle=.35)
        previous = None
        for attempt in range(7):
            pixels = reference(await game.frame(fresh=True))
            sample = pixels[100:975:8,180:1730:8]
            stable = previous is not None and cv2.norm(sample, previous, cv2.NORM_L1) / sample.size < .65
            previous = sample.copy()
            if not stable:
                await asyncio.sleep(.09)
                continue
            fix = centered_road_map_fix(pixels) or south_gate_map_fix(pixels) or camp_fix(pixels)
            if fix is not None:
                game.ctx.log("放大地图视野已稳定，已重新读取车位和车头")
                return fix[0], math.degrees(fix[1]) % 360
            if registered is not None:
                break
            await game.drag((.47, .30), (.47, .42), settle=.35)
            previous = None
        if registered is not None:
            game.ctx.log("放大图未能配准，沿用本次停车时的全图定位")
            return registered[0], math.degrees(registered[1]) % 360
        await safe_abort(game, "overworld_v2_vehicle_map_unknown", "未确认警车在营区地图上的位置",
                         evidence_label="overworld_v2_vehicle_map_unknown")
    finally:
        await game.press("Escape", settle=.40)


def launch_reference(pixels, pose):
    """Pair the stationary world-map pose with the minimap before the first W."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    mini = cv2.cvtColor(pixels[50:226,68:244], cv2.COLOR_BGR2GRAY)
    yaw = arrow(pixels, (156, 138))
    bias = angle_diff_deg(pose[1], math.degrees(yaw)) if yaw is not None else 0.
    return pose, mini, bias


async def set_patrol_reference(game, position, heading):
    """Calibrate the minimap from a parked patrol starting position."""
    game.patrol_landmark_offset = None
    game.gate_previous_mini = None
    game.gate_heading_bias = 0.
    for _ in range(8):
        pixels = reference(await game.frame(fresh=True))
        if stopped_police_meter(pixels):
            _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (position, heading))
            game.gate_last_fix_at = time.monotonic()
            landmark = vehicle_landmark_fix(pixels, with_name=True)
            if landmark and distance(position, landmark[1]) <= .04:
                offset = tuple(a - b for a, b in zip(position, landmark[1]))
                game.patrol_landmark_offset = landmark[0], offset
                game.ctx.log(f"停车标定，小地图车位修正 {offset[0]:+.3f},{offset[1]:+.3f}，车头修正 {game.gate_heading_bias:+.0f}°")
            return
        await asyncio.sleep(.12)


async def relocalize_patrol(game, *, parked=False):
    if not parked:
        await _brake_to_rest(game, "Space")
    point, heading = await vehicle_map_fix(game)
    await set_patrol_reference(game, point, heading)
    game.patrol_odometry_distance = 0.
    game.patrol_last_map_recovery = point
    game.patrol_map_relocalizations = getattr(game, "patrol_map_relocalizations", 0) + 1
    reason = "停车点校准" if parked else "小地图失去定位"
    game.ctx.log(f"巡场定位恢复 #{game.patrol_map_relocalizations}，{reason}，车位 {point[0]:.3f},{point[1]:.3f}")
    game.gate_speed_band = "zero"
    return point, heading


async def read_vehicle_pose(game, *, last_position=None, map_fallback=False, patrol=False, minimap_travel_limit=.22):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    speed = cruiser_speed_band(pixels)
    in_vehicle = speed != "unknown" or police_driver_meter(pixels) or detect_vehicle_hud(pixels) or detect_vehicle_hud(
        pixels, drive_help_hits=await game.texts((.82,.45,.175,.45)))
    if not in_vehicle:
        return None, None, False
    game.gate_speed_band = speed
    calibration = getattr(game, "patrol_landmark_offset", None)
    if calibration:
        landmark = vehicle_landmark_fix(pixels, with_name=True)
        point = landmark[1] if landmark else None
        if landmark and landmark[0] == calibration[0]:
            point = tuple(value + offset for value, offset in zip(point, calibration[1]))
    else:
        point = vehicle_landmark_fix(pixels)
    if point is None and not patrol and last_position is not None:
        x, y = last_position
        if abs(x - GATE[0]) < .055 and INNER_FORK[1] - .025 <= y <= GATE[1] + .105:
            point = south_gate_marker_below_arrow(pixels)
    if point is None and last_position is not None:
        point = vehicle_minimap_fix(pixels, last_position)
    bearing = arrow(pixels, (156,138))
    heading = (math.degrees(bearing) + getattr(game, "gate_heading_bias", 0.)) % 360 if bearing is not None else None
    max_pose_change = .06 if patrol else .17
    if point is not None and last_position is not None and distance(point, last_position) > max_pose_change:
        point = None
    mini = cv2.cvtColor(pixels[50:226,68:244], cv2.COLOR_BGR2GRAY)
    previous_mini = getattr(game, "gate_previous_mini", None)
    patrol_travel = getattr(game, "patrol_odometry_distance", 0.) if patrol else None
    if point is not None:
        game.gate_last_fix_at = time.monotonic()
        if patrol_travel is not None:
            game.patrol_odometry_distance = 0.
    elif previous_mini is not None and last_position is not None and (
        patrol_travel < minimap_travel_limit if patrol_travel is not None else
        time.monotonic() - getattr(game, "gate_last_fix_at", 0) < (3 if map_fallback else 12)
    ):
        movement = vehicle_minimap_step(previous_mini, mini, patrol=patrol)
        if movement is not None and math.hypot(*movement) <= max_pose_change:
            point = tuple(float(a+b) for a,b in zip(last_position,movement))
            if patrol_travel is not None:
                game.patrol_odometry_distance = patrol_travel + math.hypot(*movement)
    if point is not None or (not patrol and previous_mini is None):
        game.gate_previous_mini = mini
    if map_fallback and heading is None and point is not None and last_position is not None and distance(last_position, point) > .004:
        heading = bearing_deg(last_position, point)
    if map_fallback and (point is None or heading is None):
        if patrol:
            point, heading = await relocalize_patrol(game)
        else:
            await game.browser.input.hold("Space", .35)
            point, heading = await vehicle_map_fix(game)
            game.gate_heading_bias = 0.
            game.gate_previous_mini = None
        game.gate_last_fix_at = time.monotonic()
    return point, heading, True


def _roadside_pose(pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    point = (vehicle_landmark_fix(pixels)
             or vehicle_minimap_fix(pixels, (.28, 1.56), radius=.19)
             or vehicle_minimap_fix(pixels, (.573, 1.520), radius=.16))
    chassis = arrow(pixels, (156, 138))
    if point is not None and chassis is not None:
        return point, math.degrees(chassis) % 360
    return None


async def _brake_to_rest(game, key):
    ctl = game.browser.input
    await ctl.key_down(key)
    try:
        await asyncio.sleep(.4)
        for _ in range(12):
            stopped = reference(await game.frame(fresh=True))
            if stopped_police_meter(stopped):
                return stopped
            await asyncio.sleep(.12)
    finally:
        await ctl.key_up(key)
    await safe_abort(game, "overworld_v2_reverse_stop", "倒车制动后未读到零速仪表")


async def patrol_start_taps(ctl, steer=None, count=8, *, seconds=.15):
    """Start a stationary cruiser with the tap train measured at the southwest barracks."""
    try:
        if steer:
            await ctl.key_down(steer)
        for index in range(count):
            await ctl.hold("w", seconds)
            if index + 1 < count:
                await asyncio.sleep(.06)
    finally:
        if steer:
            await ctl.key_up(steer)


async def pulse_throttle(
    game,
    throttle_sec: float,
    coast_sec: float,
    *,
    steer_key: str | None = None,
    steer_seconds: float = .14,
) -> None:
    """Execute one slow `慢慢挪` pulse (`W` hold + coast) so nearby mobs flee peacefully."""
    ctl = game.browser.input
    if getattr(game, "police_first_gas_at", None) is None:
        game.police_first_gas_at = time.monotonic()
    await ctl.key_down("w")
    try:
        if steer_key in {"a", "d"}:
            await ctl.hold(steer_key, min(throttle_sec, steer_seconds))
            remaining = max(0.0, throttle_sec - min(throttle_sec, steer_seconds))
            if remaining > 0:
                await asyncio.sleep(remaining)
        else:
            await asyncio.sleep(throttle_sec)
    finally:
        await ctl.key_up("w")
    if coast_sec > 0:
        await asyncio.sleep(coast_sec)


def _on_outgoing_road(point, bend, next_point, width):
    progress = segment_progress(point, bend, next_point)
    return 0 < progress["t_raw"] <= 1 and progress["deviation"] <= width
