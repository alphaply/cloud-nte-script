"""Drive across the south entrance and stop at the first interior fork."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable

import cv2

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld.overworld_patrol import arrow

from .departure import (
    GATE_ALIGN_DEGREES,
    GATE_HALF_WIDTH,
    _gate_intercept,
    access_road_target,
    beside_roadside_tents,
    forward_steering,
    needs_southern_turn,
)
from .routes import GATE, INNER_FORK, angle_diff_deg, atlas, bearing_deg, distance
from .vehicle_control import (
    _brake_to_rest,
    _on_outgoing_road,
    _roadside_pose,
    launch_reference,
    pulse_throttle,
    read_vehicle_pose,
    safe_abort,
    vehicle_map_fix,
)
from .vision import (
    cruiser_speed_band,
    detect_vehicle_hud,
    find_cruiser,
    police_driver_meter,
    stopped_police_meter,
    vehicle_landmark_fix,
    vehicle_minimap_fix,
    vehicle_minimap_step,
)

# The manual run stopped here, inside the gate just before turning left at the fork.
FORK_APPROACH = (.514, .961)
FORK_APPROACH_RADIUS = .012
FORK_STOP_RADIUS = .027
# User-marked arrival rectangle registered to the same north-up camp atlas.
FORK_STOP_BOX = (.442, .582, .903, .977)
SOUTH_GATE_ROAD_CENTER = (.512, GATE[1])
GATE_DOORWAY_CENTER = (.516, GATE[1])
GATE_PILLAR_DEPTH = .014
GATE_PILLAR_CLEAR_X = (.512, .527)
GATE_LANE_HALF_WIDTH = .014
GATE_REVERSE_DEPTH = .055
GATE_REVERSE_TRAVEL = .048
GATE_REVERSE_SECONDS = 1.18
GATE_PILLAR_REVERSE_SECONDS = 2.40
GATE_RUNUP_MIN = .035
GATE_LINE_DISTANCE = .13
GATE_APPROACH_COMMIT_DISTANCE = .085
GATE_RUNUP_MAX_SECONDS = 7.
SOUTH_ROADSIDE_PYLON = (.477, 1.442)
WEST_OF_PYLON = (.395, 1.385)


async def _gate_map_fix(game):
    point, heading = await vehicle_map_fix(game)
    game.gate_previous_mini = None
    game.gate_heading_bias = 0.
    for _ in range(5):
        pixels = reference(await game.frame(fresh=True))
        if arrow(pixels, (156, 138)) is not None:
            _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (point, heading))
            break
        # The first frame after closing the world map can still hide the minimap.
        await asyncio.sleep(.15)
    game.gate_last_fix_at = time.monotonic()
    game.gate_pose_estimated = False
    game.gate_speed_band = cruiser_speed_band(pixels)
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
    await game.browser.input.hold("Space", .38)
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
    return access_road_target(point, fast=fast)


def _has_gate_line(point, heading):
    """Check whether continuing on the current heading clears the doorway."""
    depth = point[1] - GATE[1]
    intercept = _gate_intercept(point, heading)
    pillar_x = point[0] + max(0., depth - GATE_PILLAR_DEPTH) * math.tan(math.radians(heading))
    right_edge = point[0] > .528 and depth < .034
    pillar_left, pillar_right = GATE_PILLAR_CLEAR_X
    if point[0] < .512:
        pillar_left = .515  # The left fence can catch the nose before the gate plane.
    return (0. <= depth <= GATE_LINE_DISTANCE and not right_edge
            and abs(angle_diff_deg(0., heading)) <= 42.
            and intercept is not None
            and pillar_left <= pillar_x <= pillar_right
            and abs(GATE[0] + intercept - SOUTH_GATE_ROAD_CENTER[0]) <= GATE_LANE_HALF_WIDTH)


def _doorway_heading_error(point, heading):
    look_from = (point[0], max(point[1], GATE[1] + .045))
    # The right pillar can catch the nose before the icon reaches the gate line.
    clear_x = (.508 if point[0] > .533 and point[1] - GATE[1] >= .041 else
               .520 if point[0] < .512 else GATE_DOORWAY_CENTER[0])
    clear_center = (clear_x, GATE[1])
    desired = max(-38., min(38., bearing_deg(look_from, clear_center)))
    if point[0] < .512 and point[1] - GATE[1] >= .041:
        minimum_slope = (.515 - point[0]) / (point[1] - GATE[1] - GATE_PILLAR_DEPTH)
        maximum_slope = (.531 - point[0]) / (point[1] - FORK_APPROACH[1])
        if minimum_slope <= maximum_slope:
            desired = math.degrees(math.atan((minimum_slope + maximum_slope) / 2.))
    return angle_diff_deg(desired, heading)


def _doorway_backing_steer(point, heading):
    """While backing, swing the front toward the clear part of the doorway."""
    clear_line = _has_gate_line(point, heading)
    if clear_line and abs(angle_diff_deg(0., heading)) <= GATE_ALIGN_DEGREES:
        return None
    error = _doorway_heading_error(point, heading)
    if abs(error) <= (5. if clear_line else 1.5):
        return None
    return "a" if error > 0 else "d"


def _centered_recovery_line(point, heading):
    runup = .041 if point[0] > .528 else GATE_RUNUP_MIN - .005
    clear_x = .520 if point[0] <= .543 else .518
    return (_has_gate_line(point, heading)
            and (point[0] <= .533 or GATE[0] + _gate_intercept(point, heading) <= clear_x)
            and _straight_into_fork(point, heading)
            and runup <= point[1] - GATE[1] <= GATE_APPROACH_COMMIT_DISTANCE)


def _beside_gate_pillar(point, heading):
    # The pillar and car nose can touch before the car's map icon reaches
    # the nominal gate plane. Include measured contacts at depth .0106.
    return (-.004 <= point[1] - GATE[1] <= .040
            and abs(point[0] - GATE[0]) <= .070
            and abs(angle_diff_deg(0., heading)) <= 75.
            and (not _has_gate_line(point, heading)
                 or abs(point[0] - SOUTH_GATE_ROAD_CENTER[0]) > GATE_LANE_HALF_WIDTH))


def _at_fork(point):
    left, right, top, bottom = FORK_STOP_BOX
    if not (left <= point[0] <= right and top <= point[1] <= bottom):
        return False
    # The west branch immediately beyond the fork also provides a stopping area.
    west_branch = atlas(310, 593)  # Calibrated gate-arrival corridor on the west branch.
    approach_stop = .944 <= point[1] <= .970 and .490 <= point[0] <= .532
    return (approach_stop or distance(point, INNER_FORK) <= FORK_STOP_RADIUS or
            (point[1] < GATE[1] - .02 and _on_outgoing_road(point, INNER_FORK, west_branch, .022)))


def _straight_into_fork(point, heading):
    depth = point[1] - FORK_APPROACH[1]
    if depth <= 0 or abs(angle_diff_deg(0., heading)) > 42.:
        return False
    x = point[0] + depth * math.tan(math.radians(heading))
    return _at_fork((x, FORK_APPROACH[1]))


def _needs_fork_restage(point, heading):
    """Park before the ramp when coming through the east side of the gate."""
    return (not _at_fork(point) and point[0] >= .510 and point[1] < FORK_APPROACH[1] - .008
            and abs(angle_diff_deg(0., heading)) <= 75.)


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
    zero_frames = 0
    for _ in range(8):
        await game.browser.input.hold("Space", .38)
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        zero_frames = zero_frames + 1 if stopped_police_meter(pixels) else 0
        if zero_frames >= 2:
            break
    else:
        await safe_abort(game, "overworld_v2_gate_stop", "门内岔口未确认零速仪表",
                         position=point, state={"heading": heading, "speed": cruiser_speed_band(pixels)})

    if not getattr(game, "gate_fork_verified", False):
        parked_map = getattr(game, "last_parked_world_map", None)
        if (parked_map is not None and time.monotonic() - parked_map[0] <= 6.
                and distance(point, parked_map[1]) <= .003):
            point = parked_map[1]
        else:
            point, heading = await _gate_map_fix(game)
        game.gate_fork_verified = True
        marker = vehicle_landmark_fix(pixels, with_name=True)
        if marker and distance(point, marker[1]) <= .045:
            name, local = marker
            game.gate_fork_offset = name, tuple(a - b for a, b in zip(point, local))
    else:
        fix, yaw, seated = await read_vehicle_pose(game, last_position=point, use_drive_help=False)
        if fix is None or yaw is None or not seated:
            await safe_abort(game, "overworld_v2_gate_stop", "门内岔口未确认停车位置",
                             position=point, state={"heading": heading, "speed": "zero"})
        point, heading = fix, yaw
    if not _at_fork(point) or _needs_fork_restage(point, heading):
        return point, heading, None
    evidence = await game.capture_evidence(f"police_gate_{time.time_ns()}", frame=frame, required=True)
    game.ctx.log("已在门内第一岔口停稳")
    return point, heading, evidence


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
    await _brake_to_rest(game, "Space")
    game.ctx.log(f"倒车给 S {held:.2f} 秒，测得后移 {clearance:.3f} 地图单位，已松刹车")


async def _confirm_gate_contact(game):
    """A stopped car can still be short of the doorway after the fast window ends."""
    ctl = game.browser.input
    stationary = 0
    game.last_parked_world_map = None
    await ctl.key_down("w")
    try:
        async with asyncio.timeout(1.20):
            await asyncio.sleep(.40)
            while stationary < 2:
                speed = cruiser_speed_band(reference(await game.frame(fresh=True)))
                if speed not in ("zero", "unknown"):
                    return False
                stationary = stationary + 1 if speed == "zero" else 0
                await asyncio.sleep(.10)
    except TimeoutError:
        pass
    finally:
        await ctl.key_up("w")
    return stationary >= 2


async def _release_gate_steering(ctl, side, done, seconds):
    try:
        async with asyncio.timeout(seconds):
            await done.wait()
    except TimeoutError:
        pass
    finally:
        await ctl.key_up(side)


async def _trim_gate_runup(game, point, heading):
    """Use the space created by backing to finish lining up while moving forward."""
    depth = point[1] - GATE[1]
    error = _doorway_heading_error(point, heading)
    side, _ = forward_steering(error)
    fine_left = point[0] < .512 and .8 <= abs(error) < 3.
    if fine_left:
        side = "d" if error > 0. else "a"
    if (side is None or not .041 <= depth <= .087 or abs(point[0] - SOUTH_GATE_ROAD_CENTER[0]) > .068
            or abs(error) > 38.):
        return point, heading, False
    await pulse_throttle(game, .55 if fine_left else .74, 0., steer_key=side,
                         steer_seconds=.38 if fine_left else .68)
    await _brake_to_rest(game, "Space")
    fix, yaw, seated = await read_vehicle_pose(game, last_position=point, use_drive_help=False, motion_only=True)
    if not seated or fix is None or yaw is None or distance(point, fix) < .002:
        fix, yaw = await _gate_map_fix(game)
    game.ctx.log(f"南门短距离前摆 {side.upper()}，车位 {fix[0]:.3f},{fix[1]:.3f}，车头 {yaw:.0f}°")
    return fix, yaw, True


async def _align_and_cross(game, *, initial_pose=None, blocked=False, on_crossing=None):
    """Drive through an open line. Reposition the car only after a confirmed stall."""
    ctl = game.browser.input
    if initial_pose is None:
        await _brake_to_rest(game, "Space")
        point, heading = await _gate_map_fix(game)
    else:
        point, heading = initial_pose
    if _mapped_inside_entrance(point) or (not blocked and not _has_gate_line(point, heading)):
        return point, heading, None, []
    alignment = []
    if blocked:
        before_image = await game.capture_evidence(f"police_gate_align_before_{time.time_ns()}", fresh=False, required=True)
        enough_pose = False
        reverse_start = point
        reverse_depth = max(GATE_REVERSE_DEPTH, min(.080, point[1] - GATE[1] + .014))

        reverse_budget = GATE_PILLAR_REVERSE_SECONDS + GATE_REVERSE_SECONDS
        for attempt in range(2):
            before = point, heading
            side = _doorway_backing_steer(point, heading)
            reverse_limit = min(reverse_budget, GATE_PILLAR_REVERSE_SECONDS if side and not _has_gate_line(point, heading)
                                else GATE_REVERSE_SECONDS)
            steer_limit = min(2.05, .55 + abs(_doorway_heading_error(point, heading)) / 34.) if side else 0.
            if point[1] - GATE[1] >= GATE_RUNUP_MIN:
                near_left_pillar = point[0] < .512 and point[1] - GATE[1] < GATE_REVERSE_DEPTH
                reverse_limit = min(reverse_limit, 2. if near_left_pillar else max(.75, steer_limit + .12))
            steering_done = asyncio.Event()
            steering = None
            fresh_position = fresh_heading = False
            game.last_parked_world_map = None
            if side:
                await ctl.key_down(side)
                steering = asyncio.create_task(_release_gate_steering(ctl, side, steering_done, steer_limit))
            try:
                began = time.monotonic()
                await ctl.key_down("s")
                async with asyncio.timeout(reverse_limit):
                    while True:
                        await asyncio.sleep(.18)
                        fix, yaw, seated = await read_vehicle_pose(
                            game, last_position=point, use_drive_help=False, motion_only=True,
                        )
                        if not seated:
                            continue
                        if yaw is not None:
                            heading = yaw
                            fresh_heading = True
                        if fix is not None:
                            point = fix
                            fresh_position = distance(point, before[0]) >= .002
                        if fresh_position and fresh_heading and _centered_recovery_line(point, heading):
                            break
                        if fresh_position and (point[1] - GATE[1] >= reverse_depth
                                               or distance(point, reverse_start) >= GATE_REVERSE_TRAVEL):
                            break
                        if steering and yaw is not None and _doorway_backing_steer(point, yaw) != side:
                            steering_done.set()
            except TimeoutError:
                pass
            finally:
                try:
                    await ctl.key_up("s")
                    held = time.monotonic() - began
                finally:
                    steering_done.set()
                    if steering:
                        await steering
            reverse_budget -= held
            await _brake_to_rest(game, "Space")
            fix, yaw, seated = await read_vehicle_pose(game, last_position=point, use_drive_help=False, motion_only=True)
            if seated and yaw is not None:
                heading, fresh_heading = yaw, True
            if seated and fix is not None:
                point = fix
                fresh_position = distance(point, before[0]) >= .002

            enough_pose = fresh_position and fresh_heading
            alignment.append({"from": before[0], "from_heading": before[1], "to": point, "to_heading": heading,
                              "reverse_held_seconds": held, "steer": side})
            game.ctx.log(f"门口短倒第 {attempt + 1} 次，S+{side or '直退'} {held:.2f} 秒，"
                         f"已刹停，车位 {point[0]:.3f},{point[1]:.3f}，车头 {heading:.0f}°")
            back_from, back_heading = before
            dx, dy = point[0] - back_from[0], point[1] - back_from[1]
            backwards = -dx * math.sin(math.radians(back_heading)) + dy * math.cos(math.radians(back_heading))
            if attempt == 0 and (not enough_pose or backwards < .010 or not _centered_recovery_line(point, heading)):
                # A distorted fix at the pillar can make a short retreat look centered.
                point, heading = await _gate_map_fix(game)
                alignment[-1].update(to=point, to_heading=heading)
                enough_pose = True
            if enough_pose and not _centered_recovery_line(point, heading):
                point, heading, trimmed = await _trim_gate_runup(game, point, heading)
                if trimmed:
                    alignment[-1]["forward_trim"] = {"position": point, "heading": heading}
            if enough_pose and _centered_recovery_line(point, heading):
                break
            if reverse_budget <= 0 or (fresh_position and (
                point[1] - GATE[1] >= reverse_depth
                or distance(point, reverse_start) >= GATE_REVERSE_TRAVEL
            )):
                break
        if not enough_pose or not _centered_recovery_line(point, heading):
            game.ctx.log("短倒已结束，小地图未确认门洞直行位置，停车复核大地图一次")
            point, heading = await _gate_map_fix(game)
            alignment[-1].update(to=point, to_heading=heading)
        if not _centered_recovery_line(point, heading):
            point, heading, trimmed = await _trim_gate_runup(game, point, heading)
            if trimmed:
                alignment[-1]["forward_trim"] = {"position": point, "heading": heading}
        alignment[0]["before_evidence"] = before_image
        alignment[-1]["after_evidence"] = await game.capture_evidence(
            f"police_gate_align_after_{time.time_ns()}", fresh=True, required=True,
        )
        if not _centered_recovery_line(point, heading):
            await safe_abort(game, "overworld_v2_gate_alignment", "短倒并刹停后仍未确认门洞方向",
                             position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                             capture_map=True)

    launch = point
    before = point
    crossing_speed = None
    speed_frame = None
    speed_rank = {"10-19": 1, "20+": 2}
    fastest = None
    entered = False
    zero_samples = missing_meter = missed_line = 0
    stopped_by = "加速窗口结束"
    stalled_origin = point
    if getattr(game, "police_first_gas_at", None) is None:
        game.police_first_gas_at = time.monotonic()
    started = time.monotonic()
    depth = point[1] - GATE[1]
    speed_on_entry = getattr(game, "gate_speed_band", "unknown")
    if speed_on_entry == "20+":
        runup_seconds = max(1., min(5., depth / .030 + .30))
    else:
        # At rest the near-door launch needs less throttle than the full runup.
        runup_seconds = min(GATE_RUNUP_MAX_SECONDS, 1.05 + 46. * depth)
        if point[0] < .512 and depth <= .075:
            runup_seconds = min(runup_seconds, 2.85)
    game.ctx.log(f"车头延长线已确认通过南门，车头 {heading:.0f}°，距门线 {depth:.3f}，"
                 f"直线给油最多 {runup_seconds:.2f} 秒")
    game.last_parked_world_map = None
    await ctl.key_down("w")
    try:
        async with asyncio.timeout(runup_seconds):
            await asyncio.sleep(.55)
            while True:
                fix, yaw, seated = await read_vehicle_pose(game, last_position=point,
                                                           use_drive_help=missing_meter >= 2)
                if not seated:
                    missing_meter += 1
                    if missing_meter >= 3 and time.monotonic() - started >= 1.2:
                        stopped_by = "驾驶仪表持续不可见"
                        break
                    await asyncio.sleep(.12)
                    continue
                missing_meter = 0
                speed = getattr(game, "gate_speed_band", "unknown")
                if speed_rank.get(speed, 0) > speed_rank.get(fastest, 0):
                    fastest = speed
                    speed_frame = await game.frame(fresh=False)
                if fix is not None:
                    before, point = point, fix
                    if _crossed_south_gate(before, point):
                        entered = True
                        crossing_speed = speed
                        break
                    intercept = _gate_intercept(point, yaw if yaw is not None else heading)
                    out_of_line = intercept is not None and abs(intercept) > GATE_HALF_WIDTH
                else:
                    out_of_line = False
                changed_heading = yaw is not None and abs(angle_diff_deg(heading, yaw)) > 16.
                missed_line = missed_line + 1 if out_of_line or changed_heading else 0
                if missed_line >= 2:
                    stopped_by = "新画面连续显示偏出门洞"
                    break
                if speed == "zero" and distance(point, stalled_origin) <= .006:
                    zero_samples += 1
                else:
                    stalled_origin = point
                    zero_samples = 0
                if zero_samples >= 3 and time.monotonic() - started >= 1.2:
                    stopped_by = "持续给油但车辆无位移"
                    break
                await asyncio.sleep(.08)
    except TimeoutError:
        pass
    finally:
        await ctl.key_up("w")
    crossed_at = time.monotonic()
    await _brake_to_rest(game, "Space")
    position_source = "minimap" if entered else "map"
    if not entered:
        point, heading = await _gate_map_fix(game)
        cleared_doorway = point[1] <= GATE[1] - .004 and abs(point[0] - GATE[0]) < GATE_HALF_WIDTH
        if not ((_mapped_inside_entrance(point) or cleared_doorway) and _crossed_south_gate(launch, point)):
            if (not blocked and -.012 <= point[1] - GATE[1] <= GATE_REVERSE_DEPTH
                    and abs(point[0] - GATE[0]) <= .13):
                stalled = zero_samples >= 2 and min(distance(launch, point), distance(stalled_origin, point)) <= .008
                if not stalled and _beside_gate_pillar(point, heading):
                    stalled = await _confirm_gate_contact(game)
                    await _brake_to_rest(game, "Space")
                if stalled:
                    game.ctx.log("南门给油仍为零速且车位未动，开始短倒摆正")
                    return await _align_and_cross(game, initial_pose=(point, heading), blocked=True, on_crossing=on_crossing)
            await safe_abort(game, "overworld_v2_gate_crossing_unconfirmed", "直线起步后未确认过南门",
                             position=point, state={"heading": heading, "speed": fastest, "alignment": alignment,
                                                    "stopped_by": stopped_by}, capture_map=True)
        before = launch
    else:
        fix, yaw, seated = await read_vehicle_pose(game, last_position=point, use_drive_help=False)
        if seated and fix is not None and _mapped_inside_entrance(fix):
            point = fix
        if seated and yaw is not None:
            heading = yaw

    seat_at = getattr(game, "police_seated_at", None)
    crossing = {"from": before, "to": point, "at": crossed_at, "speed_band": crossing_speed,
                "position_source": position_source, "fastest_speed_band": fastest, "fast_entry_verified": fastest is not None,
                "throttle_seconds": round(crossed_at - started, 3), "throttle_stop": "确认过门" if entered else stopped_by,
                "seat_to_gate_seconds": round(crossed_at - seat_at, 3) if seat_at else None,
                "evidence": await game.capture_evidence(f"police_crossing_{time.time_ns()}", fresh=True, required=True)}
    if speed_frame is not None:
        crossing["speed_evidence"] = await game.capture_evidence(
            f"police_gate_speed_{time.time_ns()}", frame=speed_frame, required=True,
        )
    if on_crossing is not None:
        on_crossing(crossing)
    game.ctx.log(f"已核对过南门，进门最高读取速度档 {fastest or '未达到 10+'}，开始门内岔口制动")
    return point, heading, crossing, alignment


async def drive_to_camp_gate(
    game, *, just_boarded=False, reposition_gate=False, on_crossing: Callable[[dict], None] | None = None,
):
    """Drive directly toward the south gate and verify the parked position."""
    ctl = game.browser.input
    fixes = []
    stationary_throttle = 0.
    stationary_origin = None
    stationary_samples = 0
    previous_recovery = None
    detour_target = None
    alignment = []
    game.gate_fork_offset = None
    game.gate_fork_verified = False
    road_recoveries = 0
    alignment_start = getattr(game, "gate_alignment_started", None) or time.monotonic()
    game.gate_alignment_started = None
    alignment_seconds = None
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
    if reposition_gate:
        pose = await _gate_map_fix(game)
    elif anchor is None:
        pose = _roadside_pose(initial)
    else:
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
    turning_south = getattr(game, "gate_departure_turn_south", False) or needs_southern_turn(point, heading)
    game.gate_departure_turn_south = False
    if turning_south:
        game.ctx.log("车头朝赛旗西侧，先在公路南侧低速调头，避开北侧帐篷")
    pylon_bypass = _pylon_bypass(point)
    if pylon_bypass is not None:
        game.ctx.log("直线会经过公路旁铁塔，先走铁塔西侧再接入口")
    if not reposition_gate:
        game.gate_previous_mini = None
    game.gate_last_fix_at = time.monotonic()
    passed_gate = ((point[1] < GATE[1] and abs(point[0] - GATE[0]) < GATE_HALF_WIDTH)
                   or (pose is None and _mapped_inside_entrance(point)))
    crossing = None
    if reposition_gate and not passed_gate:
        clear_line = _has_gate_line(point, heading)
        if not clear_line and (not -.012 <= point[1] - GATE[1] <= .078 or abs(point[0] - GATE[0]) > .13):
            await safe_abort(game, "overworld_v2_gate_reposition_area", "当前车辆超出南门现场摆正范围",
                             position=point, state={"heading": heading})
        if not clear_line:
            point, heading, _ = await _trim_gate_runup(game, point, heading)
            clear_line = _has_gate_line(point, heading)
        point, heading, crossing, alignment = await _align_and_cross(
            game, initial_pose=(point, heading), blocked=not clear_line,
            on_crossing=on_crossing,
        )
        passed_gate = crossing is not None or _mapped_inside_entrance(point)
        alignment_seconds = round(time.monotonic() - alignment_start, 2)
    correcting_fork_overshoot = False
    reverse_fork_misses = 0
    best_fork_distance = math.inf
    game.gate_pose_estimated = False
    powered = False
    last_doorway_check = None
    approach_deadline = time.monotonic() + 115.
    try:
        while time.monotonic() < approach_deadline:
            estimated = game.gate_pose_estimated
            game.gate_pose_estimated = False
            restage_fork = passed_gate and _needs_fork_restage(point, heading)
            if passed_gate and not estimated and _at_fork(point) and not restage_fork:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                point, heading, evidence = await _park_at_fork(game, point, heading)
                if evidence:
                    parked_map = getattr(game, "last_parked_world_map", None)
                    map_evidence = (await game.capture_evidence(f"police_gate_map_{time.time_ns()}", frame=parked_map[2])
                                    if parked_map and distance(point, parked_map[1]) <= .003 else None)
                    return {"gate": point, "heading": heading, "fixes": fixes, "evidence": evidence,
                            "map_evidence": map_evidence,
                            "crossing": crossing, "stopped": True, "stopped_at": time.monotonic(),
                            "alignment_seconds": alignment_seconds, "alignment": alignment}
                continue
            ahead = point[1] - GATE[1]
            opens_into_gate = (not estimated and distance(point, GATE) <= GATE_APPROACH_COMMIT_DISTANCE
                               and _has_gate_line(point, heading))
            if (opens_into_gate and fixes and game.gate_speed_band == "20+"
                    and abs(angle_diff_deg(0., heading)) >= 29. and abs(fixes[-1]["yaw_change"]) >= 6.):
                # Keep coasting if the last steering input is still changing the
                # heading enough to move the nose toward a pillar.
                opens_into_gate = _has_gate_line(point, heading + .65 * fixes[-1]["yaw_change"])
            near_gate_with_stale_pose = estimated and distance(point, GATE) <= .11
            lost_near_gate = (near_gate_with_stale_pose and distance(point, GATE) <= .085
                              and (last_doorway_check is None or time.monotonic() - last_doorway_check >= 3.))
            if not passed_gate and (opens_into_gate or lost_near_gate):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                point, heading, crossing, alignment = await _align_and_cross(
                    game, initial_pose=(point, heading) if opens_into_gate else None, on_crossing=on_crossing,
                )
                if lost_near_gate:
                    last_doorway_check = time.monotonic()
                passed_gate = crossing is not None or _mapped_inside_entrance(point)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                if passed_gate:
                    alignment_seconds = round(time.monotonic() - alignment_start, 2)
                continue
            intercept = None if passed_gate else _gate_intercept(point, heading)
            approach_road = not passed_gate
            fork_target = FORK_APPROACH if point[0] >= .495 else INNER_FORK
            target = fork_target if passed_gate else _approach_target(point, game.gate_speed_band == "20+")
            if not passed_gate and 0. < ahead <= .16:
                # Catch the dirt-road centerline before the front bumper reaches the pillar.
                target = (SOUTH_GATE_ROAD_CENTER[0], GATE[1] + (.040 if ahead >= .10 else .012))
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
            if turning_south and 0. <= heading <= 112.:
                turning_south = False
                game.ctx.log("已转向公路东侧，接回入口土路")
            if turning_south and (point[1] > 1.80 or point[0] < .12):
                await ctl.release()
                powered = False
                await _brake_to_rest(game, "Space")
                await safe_abort(game, "overworld_v2_road_turn_offset", "公路南侧调头超出范围",
                                 position=point, state={"heading": heading, "speed": game.gate_speed_band})
            delta = -90. if turning_south else angle_diff_deg(bearing_deg(point, target), heading)
            old_heading = heading
            speed = game.gate_speed_band
            side, steer_time = forward_steering(delta)
            if (not passed_gate and not estimated and .055 <= ahead <= .17
                    and point[0] > .534 and delta < -8.):
                steer_time = max(steer_time, .32)
            if passed_gate and not restage_fork and _straight_into_fork(point, heading):
                side, steer_time = None, 0.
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
                overshot_fork = restage_fork or (point[1] < fork_target[1] - .004 and abs(delta) > 90)
                if overshot_fork:
                    throttle = 0.
                    if not correcting_fork_overshoot:
                        already_fixed = (reposition_gate and not fixes and crossing is None) or (
                            crossing and crossing.get("position_source") == "map" and crossing["to"] == point
                        )
                        if not already_fixed:
                            await _brake_to_rest(game, "Space")
                            point, heading = await _gate_map_fix(game)
                        game.gate_speed_band = "zero"
                        if point[1] >= GATE[1]:
                            passed_gate = False
                        elif distance(point, INNER_FORK) > .15:
                            await safe_abort(game, "overworld_v2_fork_overshot", "已开过岔口较远，已停车留图", position=point)
                        correcting_fork_overshoot = True
                        best_fork_distance = distance(point, fork_target)
                        game.ctx.log("车辆经过左转起步点，沿来路退回岔口前再停稳")
                        continue
                    if estimated or speed in ("10-19", "20+"):
                        await ctl.hold("Space", .28)
                    else:
                        reverse_error = angle_diff_deg(bearing_deg(point, fork_target) + 180., heading)
                        reverse_side, reverse_turn = forward_steering(-reverse_error)
                        if reverse_side:
                            await ctl.key_down(reverse_side)
                        try:
                            reverse_step = .95 if speed == "zero" else .50
                            await ctl.hold("s", max(reverse_step, min(.60, reverse_turn)))
                            reversing_to_fork = True
                        finally:
                            if reverse_side:
                                await ctl.key_up(reverse_side)
                elif speed == "20+":
                    await ctl.hold("Space", .24)
                    throttle = 0.
                else:
                    throttle = .28 if speed in ("zero", "1-9", "unknown") else 0.
                    if speed == "zero" and point[1] > FORK_APPROACH[1] + .008 and abs(point[0] - GATE[0]) < .03:
                        throttle = .90
                    if throttle:
                        await pulse_throttle(game, throttle, 0, steer_key=side, steer_seconds=min(.18, steer_time))
                    elif side:
                        await ctl.hold(side, min(.18, steer_time))
            else:
                speed_cap = ("10-19", "20+") if turning_south or near_gate_with_stale_pose else ("20+",)
                want_power = speed not in speed_cap if speed != "unknown" else powered
                throttle = 0.
                if want_power != powered:
                    if want_power:
                        await ctl.key_down("w")
                    else:
                        await ctl.key_up("w")
                    powered = want_power
                if side:
                    await ctl.hold(side, steer_time)
                else:
                    await asyncio.sleep(.16)
            previous = point
            point, heading, seated = await _gate_road_pose(game, previous)
            relocated = getattr(game, "gate_pose_relocated", False)
            if relocated:
                powered = False
                game.gate_pose_relocated = False
                throttle = 0.
                if point is not None and not passed_gate and _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "停车定位发现车辆提前进入营地",
                                     position=point, state={"heading": heading, "speed": game.gate_speed_band})

            if not seated or point is None or heading is None:
                await safe_abort(game, "overworld_v2_gate_pose_lost", "进营途中丢失警车位置或驾驶状态", position=previous)
            if reversing_to_fork:
                remaining = distance(point, fork_target)
                if not game.gate_pose_estimated and remaining <= best_fork_distance - .004:
                    best_fork_distance, reverse_fork_misses = remaining, 0
                else:
                    reverse_fork_misses += 1
                if reverse_fork_misses >= 6:
                    await _brake_to_rest(game, "Space")
                    await safe_abort(game, "overworld_v2_fork_reverse_stalled", "倒车未能接近岔口，已停车留图",
                                     position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
            if not passed_gate and not game.gate_pose_estimated and not relocated and _crossed_south_gate(previous, point):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "尚未摆正便驶过南门",
                                 position=point, state={"heading": heading, "speed": game.gate_speed_band})
            yaw_change = angle_diff_deg(heading, old_heading)
            fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": target,
                          "projected_gate_offset": intercept, "steer": side, "yaw_change": round(yaw_change,1)})
            phase = "公路南侧调头" if turning_south else ("入口土路" if approach_road else "门内到岔口")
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
            stall_throttle = 2.2 if distance(point, GATE) > .36 else 1.5
            if stationary_samples >= 2 and stationary_throttle >= stall_throttle:
                game.ctx.log(f"累计给油 {stationary_throttle:.2f} 秒，仪表仍为零且车位未动，开始倒车脱困")
                if powered:
                    await ctl.key_up("w")
                    powered = False
                obstacle = point
                if (not passed_gate and -.012 <= point[1] - GATE[1] <= GATE_REVERSE_DEPTH
                        and abs(point[0] - GATE[0]) <= .13):
                    point, heading, crossing, alignment = await _align_and_cross(game, blocked=True, on_crossing=on_crossing)
                    passed_gate = crossing is not None or _mapped_inside_entrance(point)
                    stationary_samples = 0
                    stationary_throttle = 0.
                    stationary_origin = None
                    if passed_gate:
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    continue
                road_recoveries += 1
                if road_recoveries > 2:
                    await _brake_to_rest(game, "Space")
                    await safe_abort(game, "overworld_v2_access_road_blocked", "入口土路两次解困后仍未推进",
                                     position=point, state={"heading": heading, "speed": game.gate_speed_band, "fixes": fixes})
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
                if not passed_gate and beside_roadside_tents(obstacle):
                    target = access_road_target(obstacle)
                    error = angle_diff_deg(bearing_deg(point, target), heading)
                    side = "d" if error > 0 else "a"
                    game.ctx.log(f"绕开赛旗帐篷，向公路一侧 W+{side.upper()}，再接入口土路")
                    await pulse_throttle(game, 1.10, 0, steer_key=side, steer_seconds=min(.82, max(.35, abs(error) / 100)))
                else:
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
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
    finally:
        if powered:
            await ctl.key_up("w")
    await _brake_to_rest(game, "Space")
    await safe_abort(game, "overworld_v2_gate_approach_timeout", "未在限时内到达南门或第一岔口",
                     position=point, state={"heading": heading, "speed": game.gate_speed_band, "fixes": fixes})
