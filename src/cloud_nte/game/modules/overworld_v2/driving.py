"""Slow pulse-throttle driving, heading steering, water crossing, and rock-stuck recovery."""

from __future__ import annotations

import asyncio

import cv2
import math
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld_v2.routes import (
    Point,
    RouteLeg,
    GATE,
    SOUTH_APPROACH,
    angle_diff_deg,
    bearing_deg,
    distance,
    is_stalled,
    segment_progress,
)
from cloud_nte.game.modules.overworld_v2.vision import detect_vehicle_hud, find_cruiser, police_driver_meter, stopped_police_meter, cruiser_speed_band, centered_road_map_fix, south_gate_map_fix, vehicle_minimap_step, vehicle_landmark_fix, vehicle_minimap_fix
from cloud_nte.runtime.browser import TaskError

# Pixels of relative mouse movement per degree of camera/vehicle heading correction.
ARRIVAL_RADIUS = 0.030
WATER_ARRIVAL_RADIUS = 0.036
STUCK_WINDOW = 4


@dataclass(frozen=True)
class CruiseResult:
    leg_index: int
    from_name: str
    to_name: str
    terrain: str
    position: Point
    pulses: int
    stuck_recoveries: int
    completed: bool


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
    from cloud_nte.game.modules.overworld.overworld_patrol import camp_fix, direction_marker

    await game.press("m", settle=.5)
    first = reference(await game.frame(fresh=True))
    registered = centered_road_map_fix(first)
    if registered is not None:
        await game.press("Escape", settle=.20)
        return registered[0], math.degrees(registered[1]) % 360
    await game.wait_text("都市闲趣", (.03,.84,.18,.15), contains=True, timeout=3)
    try:
        for attempt in range(5):
            pixels = reference(await game.frame(fresh=True))
            fix = (centered_road_map_fix(pixels) if attempt == 0 else None) or south_gate_map_fix(pixels) or camp_fix(pixels)
            if fix is not None:
                return fix[0], math.degrees(fix[1]) % 360
            if attempt == 0:
                await game.tap(.05, .369, settle=.4)
            elif attempt == 1 or direction_marker(pixels, (960, 150)):
                # Move the map down to expose the registered camp north of the roadside.
                await game.drag((.47, .24), (.47, .61), settle=.40)
            else:
                break
        await safe_abort(game, "overworld_v2_vehicle_map_unknown", "未确认警车在营区地图上的位置",
                         evidence_label="overworld_v2_vehicle_map_unknown")
    finally:
        await game.press("Escape", settle=.40)


async def read_vehicle_pose(game, *, last_position=None, map_fallback=False):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    speed = cruiser_speed_band(pixels)
    in_vehicle = speed != "unknown" or police_driver_meter(pixels) or detect_vehicle_hud(pixels) or detect_vehicle_hud(
        pixels, drive_help_hits=await game.texts((.82,.45,.175,.45)))
    if not in_vehicle:
        return None, None, False
    if not map_fallback:
        game.gate_speed_band = speed
    point = vehicle_landmark_fix(pixels) or (vehicle_minimap_fix(pixels, last_position) if last_position is not None else None)
    bearing = arrow(pixels, (156,138))
    heading = math.degrees(bearing) % 360 if bearing is not None else None
    if point is not None and last_position is not None and distance(point, last_position) > .17:
        point = None
    mini = cv2.cvtColor(pixels[50:226,68:244], cv2.COLOR_BGR2GRAY)
    previous_mini = getattr(game, "gate_previous_mini", None)
    if point is not None:
        game.gate_last_fix_at = time.monotonic()
    elif previous_mini is not None and last_position is not None and time.monotonic()-getattr(game,"gate_last_fix_at",0) < 3:
        movement = vehicle_minimap_step(previous_mini, mini)
        if movement is not None:
            point = tuple(float(a+b) for a,b in zip(last_position,movement))
    game.gate_previous_mini = mini
    if map_fallback and heading is None and point is not None and last_position is not None and distance(last_position, point) > .004:
        heading = bearing_deg(last_position, point)
    if map_fallback and (point is None or heading is None):
        await game.browser.input.hold("Space", .35)
        point, heading = await vehicle_map_fix(game)
        game.gate_previous_mini = None
        game.gate_last_fix_at = time.monotonic()
    return point, heading, True


def _roadside_pose(pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    point = vehicle_landmark_fix(pixels) or vehicle_minimap_fix(pixels, (.28, 1.56), radius=.19)
    chassis = arrow(pixels, (156, 138))
    if point is not None and chassis is not None:
        return point, math.degrees(chassis) % 360
    return None


async def _gate_road_pose(game, previous):
    for _ in range(4):
        point, heading, seated = await read_vehicle_pose(game, last_position=previous)
        if point is not None and heading is not None and seated:
            return point, heading, seated
        await asyncio.sleep(.10)
    if not seated:
        await safe_abort(game, "overworld_v2_driver_hud_lost", "仪表及驾驶操作提示均未确认", position=previous)
    await game.browser.input.key_up("w")
    missing = "车位" if point is None else "黄色箭头朝向"
    game.ctx.log(f"驾驶状态仍在，小地图缺少{missing}，重新标定车位和朝向")
    await game.browser.input.hold("Space", .38)
    point, heading = await vehicle_map_fix(game)
    game.gate_last_fix_at = time.monotonic()
    game.gate_previous_mini = None
    game.gate_pose_relocated = True
    return point, heading, True


GATE_APPROACH = SOUTH_APPROACH[-2]
GATE_ALIGN_DEGREES = 7.


async def reverse_and_stop(game, pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    ctl = game.browser.input
    pose = _roadside_pose(pixels)
    if pose:
        point, heading = pose
    else:
        bearing = arrow(pixels, (156, 138))
        heading = math.degrees(bearing) % 360 if bearing is not None else None
        point = SOUTH_APPROACH[0]
    delta = angle_diff_deg(bearing_deg(point, GATE_APPROACH), heading) if heading is not None else None
    # In reverse, steering left rotates the nose clockwise.
    side = ("a" if delta > 0 else "d") if delta is not None and abs(delta) > 12 else None
    turn_time = min(1.3, abs(delta) / 65) if side else 0.
    game.ctx.log(f"倒车起步，车头 {heading}°，后段修正 {side.upper() if side else '直退'} {turn_time:.2f} 秒")
    await ctl.key_down("s")
    try:
        await asyncio.sleep(10. - turn_time)
        if side:
            await ctl.hold(side, turn_time)
    finally:
        await ctl.key_up("s")
    await ctl.key_down("Space")
    try:
        await asyncio.sleep(.4)
        for _ in range(12):
            stopped = reference(await game.frame(fresh=True))
            if stopped_police_meter(stopped):
                game.ctx.log("倒车结束，仪表已归零，进入 10 秒对线窗口")
                return stopped, {"initial_heading": heading, "reverse_steer": side, "steer_seconds": turn_time}
            await asyncio.sleep(.12)
    finally:
        await ctl.key_up("Space")
    await safe_abort(game, "overworld_v2_reverse_stop", "倒车制动后未读到零速仪表")


async def _slow_gate_step(game, delta, speed):
    """Turn with a little rolling speed, then release steering before reading the next pose."""
    ctl = game.browser.input
    side = ("d" if delta > 0 else "a") if abs(delta) > 3 else None
    steering_time = min(.55, max(.09, abs(delta) / 105))
    if side:
        await ctl.key_down(side)
    try:
        if speed in ("zero", "1-9", "unknown"):
            if getattr(game, "police_first_gas_at", None) is None:
                game.police_first_gas_at = time.monotonic()
            gas = min(.23, steering_time) if side else .23
            await ctl.hold("w", gas)
            if side:
                await asyncio.sleep(steering_time - gas)
            return gas
        if side:
            await asyncio.sleep(steering_time)
        return 0.
    finally:
        if side:
            await ctl.key_up(side)


async def start_toward_camp(game, pixels):
    """Begin low-speed alignment immediately after reversing."""
    game.gate_alignment_started = time.monotonic()
    pose = _roadside_pose(pixels)
    if pose is None:
        return None
    point, heading = pose
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1) or distance(point, GATE) <= .037:
        return None
    target = GATE if point[1] <= GATE_APPROACH[1] else GATE_APPROACH
    delta = angle_diff_deg(bearing_deg(point, target), heading)
    await _slow_gate_step(game, delta, cruiser_speed_band(pixels))
    return {"point": point, "heading": heading, "target": target, "turn": delta}


async def drive_to_camp_gate(game, *, just_boarded=False):
    """Drive directly toward the south gate and verify the parked position."""
    ctl = game.browser.input
    fixes = []
    stationary_throttle = 0.
    stationary_origin = None
    stationary_samples = 0
    previous_obstacle = None
    previous_side = None
    alignment_start = getattr(game, "gate_alignment_started", None) or time.monotonic()
    game.gate_alignment_started = None
    alignment_seconds = None
    alignment_window_reported = False
    initial = reference(await game.frame(fresh=True))
    if not (police_driver_meter(initial) or detect_vehicle_hud(initial)
            or detect_vehicle_hud(initial, drive_help_hits=await game.texts((.82,.45,.175,.45)))):
        await safe_abort(game, "overworld_v2_not_in_vehicle", "未确认警车驾驶 HUD")
    if not just_boarded:
        for _ in range(3):
            cruiser = find_cruiser(initial)
            if cruiser is not None and .24 < cruiser.center[0] < .76 and cruiser.area_fraction > .025:
                break
            await asyncio.sleep(.18)
            initial = reference(await game.frame(fresh=True))
        else:
            await safe_abort(game, "overworld_v2_gate_vehicle_unknown", "未复核到当前所驾警车")
    point, heading = _roadside_pose(initial) or await vehicle_map_fix(game)
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1):
        await safe_abort(game, "overworld_v2_gate_start", "当前车辆位于公路进营路线之外", position=point)
    game.gate_speed_band = cruiser_speed_band(initial)
    game.gate_previous_mini = None
    game.gate_last_fix_at = time.monotonic()
    final_approach = point[1] <= GATE_APPROACH[1]
    powered = False
    try:
        while True:
            if distance(point, GATE) < .037:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                previous = None
                for _ in range(8):
                    await ctl.hold("Space", .38)
                    frame = await game.frame(fresh=True)
                    pixels = reference(frame)
                    zero = stopped_police_meter(pixels)
                    fix = vehicle_minimap_fix(pixels, point)
                    if zero and fix is None:
                        fix, heading = await vehicle_map_fix(game)
                    if fix is not None and distance(fix, GATE) >= .037:
                        point = fix
                        break
                    if fix is not None and zero:
                        if previous is not None and distance(fix, previous) <= .005:
                            evidence = await game.capture_evidence(f"police_gate_{time.time_ns()}", frame=frame, required=True)
                            game.ctx.log("已确认南门停稳，驾驶仪表归零")
                            return {"gate": fix, "fixes": fixes, "evidence": evidence, "stopped": True, "alignment_seconds": alignment_seconds}
                        previous = fix
                    else:
                        previous = None
                else:
                    await safe_abort(game, "overworld_v2_gate_stop", "南门停车位置或零速仪表未确认", position=point)
                continue
            final_approach |= distance(point, GATE_APPROACH) < .045 or point[1] <= GATE_APPROACH[1]
            target = GATE if final_approach else GATE_APPROACH
            delta = angle_diff_deg(bearing_deg(point, target), heading)
            aligned = abs(delta) <= GATE_ALIGN_DEGREES
            if aligned and alignment_seconds is None:
                alignment_seconds = round(time.monotonic() - alignment_start, 2)
                game.ctx.log(f"车头已对线，耗时 {alignment_seconds:.2f} 秒，偏角 {delta:+.0f}°")
            elif alignment_seconds is None and not alignment_window_reported and time.monotonic() - alignment_start >= 10:
                game.ctx.log(f"对线已用 10 秒，偏角 {delta:+.0f}°，继续低速修正")
                alignment_window_reported = True
            cruise = not final_approach and (aligned or (powered and abs(delta) <= 12))
            started = time.monotonic()
            if cruise:
                if not powered:
                    await ctl.key_down("w")
                    powered = True
                if abs(delta) > 3:
                    await ctl.hold("d" if delta > 0 else "a", min(.14, abs(delta)/100))
            else:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                throttle = await _slow_gate_step(game, delta, game.gate_speed_band)
            previous = point
            point, heading, seated = await _gate_road_pose(game, previous)
            if getattr(game, "gate_pose_relocated", False):
                powered = False
                game.gate_pose_relocated = False
                throttle = 0.
                cruise = False
            if not seated or point is None or heading is None:
                await safe_abort(game, "overworld_v2_gate_pose_lost", "进营途中丢失警车位置或驾驶状态", position=previous)
            fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": target})
            phase = "南门低速进场" if final_approach else ("已对线直驶" if cruise else "低速对线")
            game.ctx.log(f"{phase}，距门 {distance(point,GATE):.3f} 地图单位，坐标 {point}，车头 {heading:.0f}°，上次转向 {delta:+.0f}°")
            if cruise:
                throttle = time.monotonic() - started
            if throttle and distance(previous, point) <= .012 and stopped_police_meter(reference(await game.frame(fresh=True))):
                if stationary_origin is None:
                    stationary_origin = previous
                if distance(stationary_origin, point) <= .012:
                    stationary_throttle += throttle
                    stationary_samples += 1
                else:
                    stationary_origin = point
                    stationary_throttle = 0.
                    stationary_samples = 0
            else:
                stationary_origin = None
                stationary_throttle = 0.
                stationary_samples = 0
            if stationary_samples >= 2 and stationary_throttle >= .65:
                game.ctx.log(f"累计给油 {stationary_throttle:.2f} 秒，仪表仍为零且车位未动，开始倒车脱困")
                if powered:
                    await ctl.key_up("w")
                    powered = False
                obstacle = point
                await ctl.hold("s", 3.)
                point, heading, seated = await _gate_road_pose(game, obstacle)
                if not seated or point is None or heading is None:
                    await safe_abort(game, "overworld_v2_gate_pose_lost", "倒车后未确认车辆位置")
                turn = angle_diff_deg(bearing_deg(point, target), heading)
                side = "a" if turn < -3 else "d"
                if previous_obstacle is not None and distance(obstacle, previous_obstacle) <= .025:
                    side = "a" if previous_side == "d" else "d"
                previous_obstacle, previous_side = obstacle, side
                game.ctx.log(f"倒车 3 秒后目标偏角 {turn:+.0f}°，向{'右' if side == 'd' else '左'}绕开")
                await pulse_throttle(game, .90, 0, steer_key=side, steer_seconds=.55)
                point, heading, seated = await _gate_road_pose(game, point)
                if not seated or point is None or heading is None:
                    await safe_abort(game, "overworld_v2_gate_pose_lost", "脱困后未确认车辆位置")
                if final_approach:
                    back = angle_diff_deg(bearing_deg(point, GATE), heading)
                    if abs(back) > 3 and (back < 0) == (side == "d"):
                        await ctl.hold("a" if side == "d" else "d", min(.15, abs(back)/100))
                        point, heading, seated = await _gate_road_pose(game, point)
                        if not seated or point is None or heading is None:
                            await safe_abort(game, "overworld_v2_gate_pose_lost", "回正后未确认车辆位置")
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
    finally:
        if powered:
            await ctl.key_up("w")


async def steer_toward_bearing(game, target_bearing_deg, current_bearing_deg, *, steer_gain=1.0):
    """Steer the moving vehicle with A/D while preserving the camera orientation."""
    if current_bearing_deg is None:
        return 0.
    delta = angle_diff_deg(target_bearing_deg, current_bearing_deg)
    if abs(delta) > 6:
        await game.browser.input.hold("d" if delta > 0 else "a", min(.6, abs(delta)*steer_gain/90))
    return delta


async def recover_from_stuck(
    game,
    attempt: int,
    *,
    reverse_sec: float = 0.55,
) -> None:
    """Release throttle, short reverse (`S`), and offset steering to clear rock obstacles."""
    ctl = game.browser.input
    await ctl.release()
    steer_sign = -1.0 if attempt % 2 == 1 else 1.0
    steer_key = "a" if steer_sign < 0 else "d"
    await ctl.key_down("s")
    try:
        await asyncio.sleep(reverse_sec * 0.6)
        await ctl.hold(steer_key, reverse_sec * 0.4)
    finally:
        await ctl.key_up("s")
    await asyncio.sleep(0.15)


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


async def cruise_leg(
    game,
    leg: RouteLeg,
    *,
    max_stuck_retries: int = 3,
    max_pulses_per_waypoint: int = 28,
    pose_reader: Callable[..., Awaitable[tuple[Point | None, float | None, bool]]] | None = None,
) -> CruiseResult:
    """Drive one `RouteLeg` using slow pulse-throttle cruising, steering, and stuck recovery."""
    throttle_sec = leg.speed_profile.cruise_throttle_sec
    coast_sec = leg.speed_profile.cruise_coast_sec
    steer_gain = leg.speed_profile.steer_gain
    arrival_radius = WATER_ARRIVAL_RADIUS if leg.terrain == "water_crossing" else ARRIVAL_RADIUS

    current_pos: Point | None = leg.start
    current_heading: float | None = None
    total_pulses = 0
    stuck_recoveries = 0

    try:
        for wp_idx in range(1, len(leg.points)):
            seg_start = leg.points[wp_idx - 1]
            target = leg.points[wp_idx]
            recent_positions: list[Point] = []
            consecutive_misses = 0

            for _ in range(max_pulses_per_waypoint):
                if pose_reader is None:
                    pos, heading, in_vehicle = await read_vehicle_pose(game, last_position=current_pos, map_fallback=True)
                else:
                    pos, heading, in_vehicle = await pose_reader(game, last_position=current_pos)
                if not in_vehicle:
                    await safe_abort(
                        game,
                        "overworld_v2_not_in_vehicle",
                        f"路段 {leg.from_name}->{leg.to_name} 行驶中失去载具状态",
                        evidence_label="overworld_v2_lost_vehicle",
                        leg=leg,
                        waypoint_index=wp_idx,
                        position=pos or current_pos,
                        state={"pulses": total_pulses, "stuck_recoveries": stuck_recoveries},
                    )

                if pos is not None:
                    consecutive_misses = 0
                    prev_pos = current_pos
                    current_pos = pos
                    if heading is not None:
                        current_heading = heading
                    elif prev_pos is not None and distance(prev_pos, pos) >= 0.004:
                        current_heading = bearing_deg(prev_pos, pos)

                    if distance(current_pos, target) <= arrival_radius:
                        break
                    proj = segment_progress(current_pos, seg_start, target)
                    if proj["t_raw"] >= 1.0 and proj["remaining"] <= arrival_radius * 1.35:
                        break

                    recent_positions.append(current_pos)
                    if len(recent_positions) > STUCK_WINDOW:
                        recent_positions.pop(0)
                    if len(recent_positions) == STUCK_WINDOW and is_stalled(recent_positions):
                        if stuck_recoveries >= max_stuck_retries:
                            await safe_abort(
                                game,
                                "overworld_v2_route_blocked",
                                f"路段 {leg.from_name}->{leg.to_name} 卡阻超过 {max_stuck_retries} 次，已安全停车",
                                evidence_label="overworld_v2_stuck",
                                leg=leg,
                                waypoint_index=wp_idx,
                                position=current_pos,
                                state={
                                    "target": list(target),
                                    "pulses": total_pulses,
                                    "stuck_recoveries": stuck_recoveries,
                                },
                            )
                        stuck_recoveries += 1
                        recent_positions.clear()
                        await recover_from_stuck(game, stuck_recoveries)
                        continue
                else:
                    consecutive_misses += 1
                    if consecutive_misses >= 6:
                        await safe_abort(
                            game,
                            "overworld_v2_position_unknown",
                            f"路段 {leg.from_name}->{leg.to_name} 连续无法读取小地图坐标",
                            evidence_label="overworld_v2_pos_lost",
                            leg=leg,
                            waypoint_index=wp_idx,
                            position=current_pos,
                            state={"consecutive_misses": consecutive_misses},
                        )

                anchor = current_pos or seg_start
                target_bearing = bearing_deg(anchor, target)
                if current_heading is None:
                    await safe_abort(game, "overworld_v2_vehicle_heading_unknown", "未确认警车车头朝向", leg=leg)
                delta = angle_diff_deg(target_bearing, current_heading)
                steer_key = ("d" if delta > 0 else "a") if abs(delta) > 8 and leg.terrain != "water_crossing" else None
                await pulse_throttle(game, throttle_sec, coast_sec, steer_key=steer_key,
                                     steer_seconds=min(throttle_sec, abs(delta)*steer_gain/90))
                total_pulses += 1
            else:
                if current_pos is None or distance(current_pos, target) > arrival_radius * 2.2:
                    await safe_abort(
                        game,
                        "overworld_v2_waypoint_timeout",
                        f"路段 {leg.from_name}->{leg.to_name} 未在步数上限内到达折点 {wp_idx}",
                        evidence_label="overworld_v2_timeout",
                        leg=leg,
                        waypoint_index=wp_idx,
                        position=current_pos,
                        state={"target": list(target), "pulses": total_pulses},
                    )
    finally:
        input_ctl = getattr(getattr(game, "browser", None), "input", None)
        if input_ctl is not None:
            await input_ctl.release()

    return CruiseResult(
        leg_index=leg.index,
        from_name=leg.from_name,
        to_name=leg.to_name,
        terrain=leg.terrain,
        position=current_pos or leg.end,
        pulses=total_pulses,
        stuck_recoveries=stuck_recoveries,
        completed=True,
    )


async def cruise_route(
    game,
    legs: list[RouteLeg],
    *,
    max_stuck_retries: int = 3,
    on_leg_done: Callable[[CruiseResult], Awaitable[None]] | None = None,
    pose_reader: Callable[..., Awaitable[tuple[Point | None, float | None, bool]]] | None = None,
) -> list[CruiseResult]:
    """Execute all patrol legs sequentially with per-leg checkpoint callbacks."""
    results: list[CruiseResult] = []
    for leg in legs:
        result = await cruise_leg(
            game,
            leg,
            max_stuck_retries=max_stuck_retries,
            pose_reader=pose_reader,
        )
        results.append(result)
        if on_leg_done is not None:
            await on_leg_done(result)
    return results
