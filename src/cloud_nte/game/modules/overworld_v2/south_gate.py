"""Drive across the south entrance and stop at the first interior fork."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable

import cv2

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from .departure import GATE_HALF_WIDTH, GATE_SLOPE_DISTANCE, _gate_intercept, forward_steering
from .routes import GATE, INNER_FORK, SOUTH_APPROACH, angle_diff_deg, atlas, bearing_deg, distance
from .vehicle_control import (
    _brake_to_rest, _on_outgoing_road, _roadside_pose, launch_reference, pulse_throttle, read_vehicle_pose,
    safe_abort, vehicle_map_fix,
)
from .vision import (cruiser_speed_band, detect_vehicle_hud, find_cruiser, police_driver_meter,
                     south_gate_marker_below_arrow, stopped_police_meter, vehicle_landmark_fix,
                     vehicle_minimap_fix, vehicle_minimap_step)

# The manual run stopped here, inside the gate just before turning left at the fork.
FORK_APPROACH = (.514, .961)
FORK_APPROACH_RADIUS = .012
SOUTH_GATE_ROAD_CENTER = (.512, GATE[1])
GATE_LANE_HALF_WIDTH = .014
GATE_REVERSE_DEPTH = .055
SOUTH_ROADSIDE_PYLON = (.477, 1.442)
WEST_OF_PYLON = (.395, 1.385)


async def _gate_map_fix(game):
    point, heading = await vehicle_map_fix(game)
    pixels = reference(await game.frame(fresh=True))
    _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (point, heading))
    game.gate_last_fix_at = time.monotonic()
    game.gate_pose_estimated = False
    return point, heading


async def _gate_road_pose(game, previous):
    # The south gate marker briefly sits under the arrow. Keep rolling from
    # the last fix during that transition while the arrow remains readable.
    pose_grace = 6. if distance(previous, GATE) < .11 else 2.
    for _ in range(4):
        point, heading, seated = await read_vehicle_pose(game, last_position=previous)
        if point is not None and heading is not None and seated:
            return point, heading, seated
        if seated and heading is not None and time.monotonic() - getattr(game, "gate_last_fix_at", 0) < pose_grace:
            game.gate_pose_estimated = True
            return previous, heading, True
        await asyncio.sleep(.10)
    if not seated:
        await safe_abort(game, "overworld_v2_driver_hud_lost", "仪表及驾驶操作提示均未确认", position=previous)
    await game.browser.input.key_up("w")
    missing = "车位" if point is None else "黄色箭头朝向"
    game.ctx.log(f"驾驶状态仍在，小地图缺少{missing}，重新标定车位和朝向")
    await game.browser.input.hold("ShiftLeft", .38)
    point, heading = await _gate_map_fix(game)
    game.gate_pose_relocated = True
    return point, heading, True


def _crossed_south_gate(before, after):
    """A fast sample can span the gate without either fix landing in the doorway."""
    if before[1] < GATE[1] or after[1] >= GATE[1]:
        return False
    fraction = (before[1] - GATE[1]) / (before[1] - after[1])
    crossing_x = before[0] + fraction * (after[0] - before[0])
    return abs(crossing_x - GATE[0]) < GATE_HALF_WIDTH


def _mapped_inside_entrance(point):
    """A world-map fix beyond the wall can establish the driving phase."""
    return INNER_FORK[1] - .10 <= point[1] <= GATE[1] - .014 and abs(point[0] - GATE[0]) <= .080


def _pylon_bypass(point):
    pylon_x, pylon_y = SOUTH_ROADSIDE_PYLON
    if point[1] <= pylon_y:
        return None
    fraction = (point[1] - pylon_y) / (point[1] - GATE[1])
    crossing_x = point[0] + fraction * (GATE[0] - point[0])
    return WEST_OF_PYLON if abs(crossing_x - pylon_x) <= .032 else None


def _approach_target(point, fast):
    # The last access-road bends run northward. Interpolate ahead along
    # their centreline so an overshot waypoint is always left behind.
    y = point[1] - (.080 if fast else .055)
    road = (*SOUTH_APPROACH[4:-1], SOUTH_GATE_ROAD_CENTER)
    for a, b in zip(road, road[1:]):
        if b[1] < y <= a[1]:
            t = (y - a[1]) / (b[1] - a[1])
            return (a[0] + t * (b[0] - a[0]), y)
    return SOUTH_GATE_ROAD_CENTER if point[1] <= road[0][1] else GATE


def _doorway_backing_steer(point, heading, moving_back):
    """Steer the moving end of the car into the strip centered on the opening."""
    offset = point[0] - SOUTH_GATE_ROAD_CENTER[0]
    # Limit diagonal travel along the wall while the rear moves toward the center.
    sideways = offset if abs(offset) > GATE_LANE_HALF_WIDTH else 0.
    retreat_angle = math.degrees(math.atan2(sideways, .035))
    nose = max(-38., min(38., retreat_angle)) + (0. if moving_back else 180.)
    error = angle_diff_deg(nose, heading)
    if abs(error) <= 6:
        return None
    return "a" if (error > 0) == moving_back else "d"


def _at_fork(point):
    # The west branch immediately beyond the fork also provides a stopping area.
    west_branch = atlas(310, 593)  # Calibrated gate-arrival corridor on the west branch.
    approach_stop = point[1] < GATE[1] - .016 and distance(point, FORK_APPROACH) <= FORK_APPROACH_RADIUS
    return (approach_stop or distance(point, INNER_FORK) < .024 or
            (point[1] < GATE[1] - .02 and _on_outgoing_road(point, INNER_FORK, west_branch, .022)))


def _recovery_course(point, heading, target, obstacle, previous_recovery):
    turn = angle_diff_deg(bearing_deg(point, target), heading)
    side = ("a" if turn < 0 else "d") if abs(turn) > 3 else ("a" if point[0] >= target[0] else "d")
    if previous_recovery and obstacle[1] - GATE[1] > .16:
        previous_obstacle, previous_side = previous_recovery
        if distance(previous_obstacle, obstacle) < .035:
            # Clear the stall on the other side before tracking the access road again.
            side = "a" if previous_side == "d" else "d"
            yaw = math.radians(heading)
            offset = -.048 if side == "a" else .048
            detour = (obstacle[0] + .047 * math.sin(yaw) + offset * math.cos(yaw),
                      obstacle[1] - .047 * math.cos(yaw) + offset * math.sin(yaw))
            return side, detour
    return side, None


async def _park_at_fork(game, point, heading):
    previous = None
    for _ in range(8):
        await game.browser.input.hold("ShiftLeft", .38)
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        zero = stopped_police_meter(pixels)
        fix = (vehicle_landmark_fix(pixels) or south_gate_marker_below_arrow(pixels)
               or vehicle_minimap_fix(pixels, point))
        if zero and fix is None:
            fix, heading = await vehicle_map_fix(game)
        if fix is not None and not _at_fork(fix):
            return fix, heading, None  # Still rolling. Approach the fork again.
        if fix is not None and zero:
            if previous is not None and distance(fix, previous) <= .005:
                evidence = await game.capture_evidence(f"police_gate_{time.time_ns()}", frame=frame, required=True)
                game.ctx.log("已在门内第一岔口停稳")
                return fix, heading, evidence
            previous = fix
        else:
            previous = None
    await safe_abort(game, "overworld_v2_gate_stop", "南门停车位置或零速仪表未确认", position=point)


async def _back_away(game, obstacle, heading):
    """Back a short measured distance, with a hard limit on time holding S."""
    ctl = game.browser.input
    yaw = math.radians(heading)
    held = 0.
    clearance = 0.
    while held < 3. and clearance < .020:
        duration = min(.50, 3. - held)
        await ctl.hold("s", duration)
        held += duration
        pixels = reference(await game.frame(fresh=True))
        fix = vehicle_landmark_fix(pixels) or vehicle_minimap_fix(pixels, obstacle)
        if fix is not None and distance(obstacle, fix) <= .12:
            clearance = (obstacle[0] - fix[0]) * math.sin(yaw) + (fix[1] - obstacle[1]) * math.cos(yaw)
    await _brake_to_rest(game, "ShiftLeft")
    game.ctx.log(f"倒车给 S {held:.2f} 秒，测得后移 {clearance:.3f} 地图单位，已松手刹")


async def drive_to_camp_gate(game, *, just_boarded=False, on_crossing: Callable[[dict], None] | None = None):
    """Drive directly toward the south gate and verify the parked position."""
    ctl = game.browser.input
    fixes = []
    stationary_throttle = 0.
    stationary_origin = None
    stationary_samples = 0
    previous_recovery = None
    detour_target = None
    wall_side = 0
    wall_depth_goal = GATE_REVERSE_DEPTH
    rejoining_doorway = False
    doorway_map_checked = False
    best_wall_clearance = 0.
    unmoved_backing = 0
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
    anchor = getattr(game, "gate_launch_anchor", None) if just_boarded else None
    game.gate_launch_anchor = None
    game.gate_heading_bias = 0.
    if anchor is None:
        pose = _roadside_pose(initial)
    else:
        from cloud_nte.game.modules.overworld.overworld_patrol import arrow
        (origin, heading), parked_mini, game.gate_heading_bias = anchor
        mini = cv2.cvtColor(initial[50:226,68:244], cv2.COLOR_BGR2GRAY)
        step = vehicle_minimap_step(parked_mini, mini)
        point = origin if step is None else tuple(float(a+b) for a,b in zip(origin,step))
        yaw = arrow(initial, (156, 138))
        if yaw is not None:
            heading = (math.degrees(yaw) + game.gate_heading_bias) % 360
        pose = point, heading
    point, heading = pose or await vehicle_map_fix(game)
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1):
        await safe_abort(game, "overworld_v2_gate_start", "当前车辆位于公路进营路线之外", position=point)
    game.gate_speed_band = cruiser_speed_band(initial)
    pylon_bypass = _pylon_bypass(point)
    if pylon_bypass is not None:
        game.ctx.log("直线会经过公路旁铁塔，先走铁塔西侧再接入口")
    game.gate_previous_mini = None
    game.gate_last_fix_at = time.monotonic()
    passed_gate = ((point[1] < GATE[1] and abs(point[0] - GATE[0]) < GATE_HALF_WIDTH)
                   or (pose is None and _mapped_inside_entrance(point)))
    crossing = None
    correcting_fork_overshoot = False
    reverse_fork_misses = 0
    best_fork_distance = math.inf
    game.gate_pose_estimated = False
    powered = False
    easing_into_gate = False
    entry_brake_used = False
    try:
        while True:
            estimated = game.gate_pose_estimated
            game.gate_pose_estimated = False
            if not estimated and _at_fork(point):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                point, heading, evidence = await _park_at_fork(game, point, heading)
                if evidence:
                    return {"gate": point, "heading": heading, "fixes": fixes, "evidence": evidence,
                            "crossing": crossing, "stopped": True, "stopped_at": time.monotonic(),
                            "alignment_seconds": alignment_seconds}
                continue
            final_approach = distance(point, GATE) <= GATE_SLOPE_DISTANCE
            lateral = point[0] - GATE[0]
            ahead = point[1] - GATE[1]
            if not estimated and ahead > .014:
                passed_gate = False
                if ahead > .085:
                    easing_into_gate = False
                    entry_brake_used = False
            intercept = None if passed_gate else _gate_intercept(point, heading)
            aimed_inside = intercept is not None and abs(intercept) < GATE_HALF_WIDTH
            aimed_at_doorway = (intercept is not None
                                and abs(intercept + GATE[0] - SOUTH_GATE_ROAD_CENTER[0]) <= GATE_LANE_HALF_WIDTH)
            if (wall_side == 0 and not estimated and not passed_gate and -.014 <= ahead < .045
                    and abs(lateral) > GATE_HALF_WIDTH and not aimed_inside):
                wall_side = 1 if lateral > 0 else -1
                best_wall_clearance = ahead
                wall_depth_goal = max(GATE_REVERSE_DEPTH, ahead + .020)
                rejoining_doorway = True
            if wall_side:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not doorway_map_checked:
                    await _brake_to_rest(game, "ShiftLeft")
                    point, heading = await _gate_map_fix(game)
                    doorway_map_checked = True
                    if _mapped_inside_entrance(point):
                        passed_gate, wall_side = True, 0
                    else:
                        offset = point[0] - SOUTH_GATE_ROAD_CENTER[0]
                        wall_side = 1 if offset > 0 else -1
                        best_wall_clearance = point[1] - GATE[1]
                        wall_depth_goal = max(GATE_REVERSE_DEPTH, best_wall_clearance + .020)
                        game.ctx.log(f"大地图已定位门柱旁车位，离入口中线 {offset:+.3f}，车头 {heading:.0f}°")
                    continue
                outside_strip = abs(point[0] - SOUTH_GATE_ROAD_CENTER[0]) > GATE_LANE_HALF_WIDTH
                backing_into_strip = outside_strip and not aimed_at_doorway and ahead < wall_depth_goal + .035
                if ahead < wall_depth_goal or backing_into_strip or estimated:
                    moving_back = math.cos(math.radians(heading)) >= 0
                    side = _doorway_backing_steer(point, heading, moving_back)
                    if unmoved_backing % 4 in (2, 3):
                        side = ("d" if side == "a" else "a") if side else ("a" if wall_side < 0 else "d")
                    if side:
                        await ctl.key_down(side)
                    try:
                        await ctl.hold("s" if moving_back else "w", .45)
                    finally:
                        if side:
                            await ctl.key_up(side)
                    point, heading, _ = await _gate_road_pose(game, point)
                    if getattr(game, "gate_pose_relocated", False):
                        game.gate_pose_relocated = False
                        if _mapped_inside_entrance(point):
                            passed_gate, wall_side, unmoved_backing = True, 0, 0
                            continue
                    if point[1] - GATE[1] > best_wall_clearance + .004:
                        best_wall_clearance, unmoved_backing = point[1] - GATE[1], 0
                    else:
                        unmoved_backing += 1
                    if unmoved_backing == 4:
                        await _brake_to_rest(game, "ShiftLeft")
                        point, heading = await _gate_map_fix(game)
                        if _mapped_inside_entrance(point):
                            passed_gate, wall_side, unmoved_backing = True, 0, 0
                            continue
                        if point[1] - GATE[1] > best_wall_clearance + .004:
                            best_wall_clearance, unmoved_backing = point[1] - GATE[1], 0
                    elif unmoved_backing >= 8:
                        await safe_abort(game, "overworld_v2_wall_clearance", "退离围墙仍无位移，已记录车位", position=point)
                    game.ctx.log(f"门外让出转弯距离，{'S' if moving_back else 'W'}+{(side or '—').upper()}，"
                                 f"距墙 {point[1]-GATE[1]:.3f}，离入口中线 {point[0]-SOUTH_GATE_ROAD_CENTER[0]:+.3f}")
                    continue
                await _brake_to_rest(game, "ShiftLeft")
                point, heading, _ = await _gate_road_pose(game, point)
                wall_side = 0
                unmoved_backing = 0
                entry_brake_used = False
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                continue
            target = INNER_FORK if passed_gate else GATE
            points_through_gate = intercept is not None and abs(intercept) < GATE_HALF_WIDTH * (.60 if final_approach else 1.)
            approach_road = not passed_gate and ahead > 0 and point[1] <= SOUTH_APPROACH[4][1]
            if approach_road:
                target = _approach_target(point, game.gate_speed_band == "20+")
            if rejoining_doorway and not passed_gate:
                if aimed_at_doorway and not estimated:
                    rejoining_doorway = False
                    game.ctx.log("箭头已指入门洞中间，继续向前过门")
                elif ahead >= .014:
                    target = (SOUTH_GATE_ROAD_CENTER[0], max(GATE[1] + .010, point[1] - .035))
            if pylon_bypass is not None:
                if passed_gate or point[1] <= pylon_bypass[1] + .018:
                    pylon_bypass = None
                else:
                    target = pylon_bypass
            if detour_target is not None:
                if passed_gate or ahead <= .12 or point[1] < detour_target[1] + .012 or distance(point, detour_target) < .020:
                    detour_target = None
                else:
                    target = detour_target
            if not passed_gate and abs(ahead) < .014 and abs(lateral) < GATE_HALF_WIDTH:
                target = INNER_FORK
            delta = angle_diff_deg(bearing_deg(point, target), heading)
            if points_through_gate and not estimated and alignment_seconds is None:
                alignment_seconds = round(time.monotonic() - alignment_start, 2)
                game.ctx.log(f"车头已对线，耗时 {alignment_seconds:.2f} 秒，偏角 {delta:+.0f}°")
            elif alignment_seconds is None and not alignment_window_reported and time.monotonic() - alignment_start >= 10:
                game.ctx.log(f"尚未对准门洞，当前箭头偏差 {delta:+.0f}°")
                alignment_window_reported = True
            old_heading = heading
            speed = game.gate_speed_band
            side, steer_time = forward_steering(delta)
            if estimated:
                if not passed_gate and distance(point, GATE) < .11:
                    # Use the fresh arrow to trim heading while the gate marker overlaps it.
                    steer_time = min(steer_time, .12)
                else:
                    side, steer_time = None, 0.
            started = time.monotonic()
            reversing_to_fork = False
            if passed_gate:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                overshot_fork = point[1] < INNER_FORK[1] - .01 and abs(delta) > 90
                if overshot_fork:
                    throttle = 0.
                    if not correcting_fork_overshoot:
                        await _brake_to_rest(game, "ShiftLeft")
                        point, heading = await _gate_map_fix(game)
                        game.gate_speed_band = "zero"
                        if point[1] >= GATE[1]:
                            passed_gate = False
                        elif distance(point, INNER_FORK) > .15:
                            await safe_abort(game, "overworld_v2_fork_overshot", "已开过岔口较远，已停车留图", position=point)
                        correcting_fork_overshoot = True
                        best_fork_distance = distance(point, INNER_FORK)
                        game.ctx.log("已越过岔口，停车定位后沿来路退回")
                        continue
                    if estimated or speed in ("10-19", "20+"):
                        await ctl.hold("ShiftLeft", .28)
                    else:
                        reverse_error = angle_diff_deg(bearing_deg(point, INNER_FORK) + 180., heading)
                        reverse_side, reverse_turn = forward_steering(-reverse_error)
                        if reverse_side:
                            await ctl.key_down(reverse_side)
                        try:
                            await ctl.hold("s", max(.58 if speed == "zero" else .32, min(.60, reverse_turn)))
                            reversing_to_fork = True
                        finally:
                            if reverse_side:
                                await ctl.key_up(reverse_side)
                elif speed == "20+":
                    await ctl.hold("ShiftLeft", .24)
                    throttle = 0.
                else:
                    throttle = .28 if speed in ("zero", "1-9", "unknown") else 0.
                    if throttle:
                        await pulse_throttle(game, throttle, 0, steer_key=side, steer_seconds=min(.18, steer_time))
                    elif side:
                        await ctl.hold(side, min(.18, steer_time))
            else:
                # Keep traction uphill until the car is lined up for the opening.
                want_power = speed != "20+" if speed != "unknown" else powered
                if not estimated and aimed_inside and 0 < ahead <= .075:
                    easing_into_gate = True
                throttle = 0.
                if rejoining_doorway:
                    # Keep enough motion for A/D, then reread the arrow before committing.
                    want_power = False
                    throttle = {"zero": .48, "1-9": .26}.get(speed, 0.)
                    if speed == "20+":
                        await ctl.hold("ShiftLeft", .15)
                elif easing_into_gate:
                    # Gate landmark fixes can lag behind the moving car. Limit
                    # each push so an old position cannot keep W down into the fork.
                    want_power = False
                    throttle = {"zero": .45, "1-9": .24}.get(speed, 0.)
                    if throttle:
                        entry_brake_used = False
                if want_power != powered:
                    if want_power:
                        await ctl.key_down("w")
                    else:
                        await ctl.key_up("w")
                    powered = want_power
                if easing_into_gate and not entry_brake_used and speed == "20+":
                    # The fork is only .049 map units past the gate. Bleed some
                    # speed while rolling uphill; low-speed frames still get W.
                    await ctl.hold("ShiftLeft", .12)
                    entry_brake_used = True
                if throttle:
                    await pulse_throttle(game, throttle, 0, steer_key=side, steer_seconds=steer_time)
                elif side:
                    await ctl.hold(side, steer_time)
            previous = point
            point, heading, seated = await _gate_road_pose(game, previous)
            relocated = getattr(game, "gate_pose_relocated", False)
            if relocated:
                powered = False
                game.gate_pose_relocated = False
                throttle = 0.
                if point is not None and not passed_gate and _mapped_inside_entrance(point):
                    passed_gate = True
                    game.ctx.log("大地图确认车已在门内，继续到第一岔口")

            if not seated or point is None or heading is None:
                await safe_abort(game, "overworld_v2_gate_pose_lost", "进营途中丢失警车位置或驾驶状态", position=previous)
            if reversing_to_fork:
                remaining = distance(point, INNER_FORK)
                if not game.gate_pose_estimated and remaining <= best_fork_distance - .004:
                    best_fork_distance, reverse_fork_misses = remaining, 0
                else:
                    reverse_fork_misses += 1
                if reverse_fork_misses >= 6:
                    await _brake_to_rest(game, "ShiftLeft")
                    await safe_abort(game, "overworld_v2_fork_reverse_stalled", "倒车未能接近岔口，已停车留图", position=point)
            if not game.gate_pose_estimated and not relocated and _crossed_south_gate(previous, point):
                passed_gate = True
                crossed_at = time.monotonic()
                if powered:
                    await ctl.key_up("w")
                    powered = False
                speed_at_crossing = game.gate_speed_band
                if speed_at_crossing == "20+" or (speed_at_crossing != "zero" and _at_fork(point)):
                    await ctl.hold("ShiftLeft", .38)
                if crossing is None:
                    seat_at = getattr(game, "police_seated_at", None)
                    crossing = {"from": previous, "to": point, "at": crossed_at,
                                "seat_to_gate_seconds": round(crossed_at-seat_at, 3) if seat_at else None,
                                "evidence": await game.capture_evidence(f"police_crossing_{time.time_ns()}", fresh=True, required=True)}
                    if on_crossing is not None:
                        on_crossing(crossing)
                    game.ctx.log("车位轨迹穿过南门，开始门内制动")
            yaw_change = angle_diff_deg(heading, old_heading)
            fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": target,
                          "projected_gate_offset": intercept, "steer": side, "yaw_change": round(yaw_change,1)})
            phase = "门内到岔口" if passed_gate else ("入口土路" if approach_road else "起步直行")
            drive_action = "倒车" if reversing_to_fork else ("给油" if powered or throttle else "收油")
            game.ctx.log(f"{phase}，仪表 {speed}，{drive_action}，"
                         f"目标偏角 {delta:+.0f}°，转向 {(side or '—').upper()}，"
                         f"车头 {old_heading:.0f}°→{heading:.0f}°，距门 {distance(point,GATE):.3f}")
            if powered:
                throttle = time.monotonic() - started
            # At the entrance the marker can overlap the arrow for several frames.
            # Repeated zero-speed readings after forward input still show a stall there.
            if (throttle and game.gate_speed_band == "zero" and distance(previous, point) <= .012
                    and (not game.gate_pose_estimated or distance(point, GATE) < .11)):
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
            stall_throttle = 2.2 if distance(point, GATE) > .36 else (1.5 if final_approach else .65)
            if stationary_samples >= 2 and stationary_throttle >= stall_throttle:
                game.ctx.log(f"累计给油 {stationary_throttle:.2f} 秒，仪表仍为零且车位未动，开始倒车脱困")
                if powered:
                    await ctl.key_up("w")
                    powered = False
                obstacle = point
                cross_track = obstacle[0] - SOUTH_GATE_ROAD_CENTER[0]
                depth = obstacle[1] - GATE[1]
                if not passed_gate and -.010 <= depth <= .075:
                    wall_side = 1 if cross_track > 0 else -1
                    wall_depth_goal = max(GATE_REVERSE_DEPTH, depth + .020)
                    best_wall_clearance = depth
                    unmoved_backing = 0
                    rejoining_doorway = True
                    game.ctx.log("门柱旁未推进，倒车带方向退入入口中线附近")
                    continue
                await _back_away(game, obstacle, heading)
                point, heading = await _gate_map_fix(game)
                if not passed_gate and _mapped_inside_entrance(point):
                    passed_gate = True
                    stationary_samples = 0
                    stationary_throttle = 0.
                    stationary_origin = None
                    game.ctx.log("脱困定位确认车已在门内，继续到第一岔口")
                    continue
                target = INNER_FORK if passed_gate else pylon_bypass or _approach_target(point, False)
                side, detour_target = _recovery_course(point, heading, target, obstacle, previous_recovery)
                previous_recovery = (obstacle, side)
                if detour_target is None:
                    game.ctx.log(f"倒车后 W+{side.upper()} 绕开，重新接入口土路")
                    await pulse_throttle(game, .90, 0, steer_key=side, steer_seconds=.35)
                else:
                    game.ctx.log(f"同一位置再次受阻，换侧 W+{side.upper()}，绕过后再并回入口土路")
                    await pulse_throttle(game, 1.10, 0, steer_key=side, steer_seconds=.58)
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
