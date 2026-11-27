"""Slow pulse-throttle driving, heading steering, water crossing, and rock-stuck recovery."""

from __future__ import annotations

import asyncio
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
    path_progress,
    segment_progress,
)
from cloud_nte.game.modules.overworld_v2.vision import detect_vehicle_hud, find_cruiser, police_driver_meter, vehicle_minimap_fix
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
    await game.wait_text("都市闲趣", (.03,.84,.18,.15), contains=True, timeout=3)
    try:
        for attempt in range(5):
            pixels = reference(await game.frame(fresh=True))
            fix = camp_fix(pixels)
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
    in_vehicle = police_driver_meter(pixels) or detect_vehicle_hud(pixels) or detect_vehicle_hud(
        pixels, drive_help_hits=await game.texts((.82,.45,.175,.45)))
    if not in_vehicle:
        return None, None, False
    point = vehicle_minimap_fix(pixels, last_position) if last_position is not None else None
    bearing = arrow(pixels, (156,138))
    heading = math.degrees(bearing) % 360 if bearing is not None else None
    if point is not None and last_position is not None and distance(point, last_position) > .17:
        point = None
    if map_fallback and (point is None or heading is None):
        await game.browser.input.hold("Space", .35)
        point, heading = await vehicle_map_fix(game)
    if heading is None and point is not None and last_position is not None and distance(last_position, point) > .004:
        heading = bearing_deg(last_position, point)
    return point, heading, True


def _south_road_target(point):
    first = segment_progress(point, *SOUTH_APPROACH[:2])
    if first["t_raw"] < 0 and distance(point, SOUTH_APPROACH[0]) >= .04:
        return 0
    index = path_progress(point, SOUTH_APPROACH)["segment_index"] + 1
    if distance(point, SOUTH_APPROACH[index]) < .040:
        index = min(index + 1, len(SOUTH_APPROACH) - 1)
    return index


def _roadside_pose(pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    point = vehicle_minimap_fix(pixels, (.28, 1.56), radius=.19)
    chassis = arrow(pixels, (156, 138))
    if point is not None and chassis is not None:
        return point, math.degrees(chassis) % 360
    return None


async def _drive_road_pulse(game, point, heading, index):
    target = SOUTH_APPROACH[index]
    delta = angle_diff_deg(bearing_deg(point, target), heading)
    duration = .85 if abs(delta) > 70 else min(1.65, max(.50, distance(point, target) * 12))
    steer = ("d" if delta > 0 else "a") if abs(delta) > 6 else None
    await pulse_throttle(game, duration, 0, steer_key=steer, steer_seconds=abs(delta) / 80)
    return round(delta, 1)


async def start_toward_camp(game, pixels):
    """Use the confirmed driver's frame for the first powered turn."""
    pose = _roadside_pose(pixels)
    if pose is None:
        return None
    point, heading = pose
    if not (.13 <= point[0] <= .63 and .93 <= point[1] <= 1.68) or distance(point, GATE) <= .037:
        return None
    index = _south_road_target(point)
    turn = await _drive_road_pulse(game, point, heading, index)
    return {"point": point, "heading": heading, "target": index, "turn": turn}


async def drive_to_camp_gate(game, *, just_boarded=False):
    """Follow the south access road at travel speed, brake and verify the gate before patrolling."""
    ctl = game.browser.input
    fixes = []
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
    if distance(point, GATE) <= .037:
        return {"fixes": [point], "gate": point}
    if not (.13 <= point[0] <= .63 and .93 <= point[1] <= 1.68):
        await safe_abort(game, "overworld_v2_gate_start", "当前车辆位于公路进营路线之外", position=point)
    index = _south_road_target(point)
    for step in range(48):
        target = SOUTH_APPROACH[index]
        gap = distance(point, target)
        if gap < .040 and index < len(SOUTH_APPROACH)-1:
            index += 1
            continue
        if distance(point, GATE) < .037:
            await ctl.hold("Space", .30)
            evidence = await game.capture_evidence(f"police_gate_{time.time_ns()}", fresh=True, required=True)
            return {"gate": point, "fixes": fixes, "evidence": evidence}
        delta = await _drive_road_pulse(game, point, heading, index)
        await asyncio.sleep(.10)
        previous = point
        point, heading, seated = await read_vehicle_pose(game, last_position=previous, map_fallback=True)
        if not seated or point is None or heading is None:
            await safe_abort(game, "overworld_v2_gate_pose_lost", "进营途中丢失警车位置或驾驶状态", position=previous)
        fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": index})
        if step % 3 == 0:
            game.ctx.log(f"警车进营，折点 {index+1}/{len(SOUTH_APPROACH)}，坐标 {point}")
        if len(fixes) >= 6 and max(distance(f["point"], point) for f in fixes[-5:]) < .012:
            await safe_abort(game, "overworld_v2_gate_stalled", "警车在进营弯道受阻", position=point, state={"fixes": fixes})
    await safe_abort(game, "overworld_v2_gate_unconfirmed", "未在限定行驶段内抵达南门", position=point,
                     state={"fixes": fixes})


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
