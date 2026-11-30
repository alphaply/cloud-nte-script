"""Drive across the south entrance and stop at the first interior fork."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable

import cv2

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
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
from .parking import (
    GATE_INSIDE_DEPTH,
    TARGET,
    align_parking,
    in_parking_area,
    on_entry_line,
)
from .routes import GATE, INNER_FORK, angle_diff_deg, atlas, bearing_deg, distance
from .speed_control import LongitudinalMotion, SpeedSample, dashboard_kmh, road_action
from .vehicle_control import (
    _brake_to_rest,
    _checkpoint_motion,
    _driving_minimap,
    _on_outgoing_road,
    _roadside_pose,
    launch_reference,
    limit_gate_map_reads,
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
    south_gate_landmark_position,
    south_gate_marker_below_arrow,
    stopped_police_meter,
    vehicle_landmark_fix,
    vehicle_minimap_fix,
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
GATE_ACCESS_ROAD_DEPTH = .16
GATE_ENTRY_CALIBRATION_DEPTH = .13
GATE_WALL_LATERAL = .025
GATE_REPOSITION_ROAD_DISTANCE = .80
GATE_RUNUP_MAX_SECONDS = 7.
GATE_CROSSING_RATE = {"1-9": .009, "10-19": .020, "20+": .033}
SOUTH_ROADSIDE_PYLON = (.477, 1.442)
WEST_OF_PYLON = (.395, 1.385)


async def _gate_map_fix(game, *, phase="entry"):
    game.gate_map_phase = phase
    try:
        point, heading = await vehicle_map_fix(game)
    finally:
        game.gate_map_phase = "driving"
    parked_map = getattr(game, "last_parked_world_map", None)
    if phase in ("entry", "recovery"):
        evidence = (await game.capture_evidence(f"police_gate_{phase}_map_{time.time_ns()}", frame=parked_map[2])
                    if parked_map is not None and parked_map[1] == point else None)
        fix = {"position": point, "heading": heading, "map_evidence": evidence}
        if phase == "entry":
            game.gate_entry_fix = fix
        else:
            game.gate_recovery_fix = fix
    label = {"entry": "门前校准", "road": "公路补定位", "recovery": "失位恢复"}[phase]
    game.ctx.log(f"{label}大地图，车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°，距门 {distance(point, GATE):.3f}")
    await _anchor_gate_pose(game, point, heading)
    game.gate_map_anchored = True
    in_gate_area = _near_gate_area(point)
    entry_already_anchored = getattr(game, "gate_entry_anchored", False)
    game.gate_entry_anchored = in_gate_area if phase == "entry" else entry_already_anchored or (phase == "recovery" and in_gate_area)
    game.gate_motion_only = game.gate_entry_anchored and in_gate_area
    if _near_gate_area(point):
        game.gate_doorway_hint = time.monotonic(), point
    if not game.gate_motion_only:
        sampled_at = time.monotonic()
        game.gate_road_motion = point, heading, sampled_at, sampled_at
    return point, heading


def _can_read_recovery_map(game):
    reads = getattr(game, "gate_map_reads", {})
    return getattr(game, "gate_map_phase", None) == "driving" and "recovery" not in reads and "final" not in reads


async def _anchor_gate_pose(game, point, heading):
    game.gate_previous_mini = None
    game.gate_heading_bias = 0.
    for _ in range(5):
        pixels = reference(await game.frame(fresh=True))
        if arrow(pixels, (156, 138)) is not None:
            _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (point, heading))
            break
        # The first frame after closing the world map can still hide the minimap.
        await asyncio.sleep(.15)
    else:
        _, game.gate_previous_mini, _ = launch_reference(pixels, (point, heading))
    mark = _gate_landmark(pixels)
    game.gate_landmark_reference = (mark[0], _pose_offset(point, mark[1])) if mark else None
    road = vehicle_minimap_fix(pixels, point, radius=.085, allow_low_contrast=True)
    game.gate_road_offset = _pose_offset(point, road) if road is not None else None
    game.gate_last_fix_at = time.monotonic()
    game.gate_pose_estimated = False
    game.gate_speed_band = cruiser_speed_band(pixels)


def _gate_landmark(pixels):
    mark = vehicle_landmark_fix(pixels, with_name=True)
    if mark:
        return mark
    lower = south_gate_marker_below_arrow(pixels)
    return ("gate_below_arrow", lower) if lower is not None else None


def _pose_offset(point, reading):
    return tuple(a - b for a, b in zip(point, reading))


def _near_gate_area(point):
    return abs(point[0] - GATE[0]) <= .13 and GATE[1] - .10 <= point[1] <= GATE[1] + GATE_ACCESS_ROAD_DEPTH


def _gate_location_confirmed(game, point):
    if getattr(game, "gate_motion_only", False):
        return True
    hint = getattr(game, "gate_doorway_hint", None)
    return hint is not None and time.monotonic() - hint[0] <= 3. and distance(point, hint[1]) <= .035


def _wall_restage_side(point, heading):
    lateral = point[0] - GATE[0]
    if (GATE[1] - GATE_INSIDE_DEPTH <= point[1] <= GATE[1] + GATE_ENTRY_CALIBRATION_DEPTH
            and abs(lateral) > GATE_WALL_LATERAL and not _has_gate_line(point, heading)):
        return "a" if lateral > 0. else "d"
    return None


async def _read_gate_pose(game, point, *, use_drive_help=False, motion_only=False, expected=None, check_road=False,
                          road_bridge=False):
    anchored = getattr(game, "gate_entry_anchored", False)
    gate_motion_only = getattr(game, "gate_motion_only", anchored) or motion_only
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    previous_mini = getattr(game, "gate_previous_mini", None)
    previous_road_motion = getattr(game, "gate_road_motion", None)
    game.gate_pose_source = None
    fix, yaw, seated = await read_vehicle_pose(
        game, last_position=point, use_drive_help=use_drive_help, motion_only=gate_motion_only,
        frame=frame, pose_change_limit=.065, road_bridge=road_bridge,
    )
    if not seated:
        return fix, yaw, seated
    estimated = getattr(game, "gate_pose_estimated", False)
    landmark = south_gate_landmark_position(pixels)
    verified = landmark is not None and (gate_motion_only or distance(point, landmark) <= .065)
    if verified:
        fix = landmark
        game.gate_pose_source = "landmark"
    elif anchored or getattr(game, "gate_map_anchored", False):
        target = expected or point
        mark = _gate_landmark(pixels)
        previous_mark = getattr(game, "gate_landmark_reference", None)
        road_offset = getattr(game, "gate_road_offset", None)
        reading = offset = None
        if mark and previous_mark and mark[0] == previous_mark[0]:
            reading, offset = mark[1], previous_mark[1]
        elif check_road and road_offset is not None:
            prior = _pose_offset(target, road_offset)
            reading, offset = vehicle_minimap_fix(pixels, prior, radius=.060, allow_low_contrast=True), road_offset
        if reading is not None:
            calibrated = tuple(a + b for a, b in zip(reading, offset))
            if distance(calibrated, target) <= (.050 if expected is not None else .028):
                fix = calibrated
                verified = check_road
                game.gate_pose_source = "calibrated_minimap"
    if not gate_motion_only and not verified and fix is not None and _near_gate_area(fix):
        # Do not switch an ordinary dirt-road pose to the doorway on a single
        # absolute match. Verify it against the road and frame-to-frame travel.
        mini = _driving_minimap(pixels)
        motion = _checkpoint_motion(previous_mini, mini) if previous_mini is not None else None
        tracked = tuple(a + b for a, b in zip(point, motion)) if motion is not None else None
        road = vehicle_minimap_fix(pixels, fix, radius=.060)
        verified = tracked is not None and road is not None and distance(road, tracked) <= .018 and distance(road, fix) <= .025
        fix = road if verified else tracked if tracked is not None else fix if estimated else None
        if verified:
            game.gate_pose_source = "calibrated_minimap"
    if verified and _near_gate_area(fix):
        game.gate_doorway_hint = time.monotonic(), fix
    if verified:
        game.gate_pose_estimated = False
    if fix is not None:
        if verified or not estimated:
            game.gate_last_fix_at = time.monotonic()
        game.gate_previous_mini = _driving_minimap(pixels)
        if road_bridge and yaw is not None and getattr(game, "gate_road_motion", None) is not None:
            _, _, sampled_at, visual_at = game.gate_road_motion
            game.gate_road_motion = fix, yaw, sampled_at, sampled_at if verified else visual_at
    else:
        game.gate_previous_mini = previous_mini
        game.gate_road_motion = previous_road_motion
    speed = getattr(game, "gate_speed_band", "unknown")
    game.gate_speed_sample = SpeedSample(getattr(frame, "captured_at", time.monotonic()),
                                        fix if not getattr(game, "gate_pose_estimated", False) else None,
                                        yaw, speed, dashboard_kmh(pixels, speed))
    return fix, yaw, seated


async def _stopped_gate_pose(game, point, *, straight_heading=None, motion_only=True, expected=None, allow_missing=False):
    for _ in range(4):
        fix, yaw, seated = await _read_gate_pose(game, point, motion_only=motion_only, expected=expected, check_road=True)
        if seated and fix is not None and (yaw is not None or straight_heading is not None):
            return fix, yaw if yaw is not None else straight_heading
        await asyncio.sleep(.10)
    if allow_missing:
        return None, None
    await safe_abort(game, "overworld_v2_gate_pose_lost", "停稳后未确认警车小地图相对位置或朝向",
                     position=point, capture_map=True)


async def _gate_road_pose(game, previous):
    # The south gate marker briefly sits under the arrow. Keep rolling from
    # the last fix during that transition while the arrow remains readable.
    pose_grace = 6. if distance(previous, GATE) < .11 else 2.
    for _ in range(4):
        point, heading, seated = await _read_gate_pose(game, previous, use_drive_help=True, road_bridge=True)
        if point is not None and heading is not None and seated:
            return point, heading, seated
        if seated and heading is not None and time.monotonic() - getattr(game, "gate_last_fix_at", 0) < pose_grace:
            game.gate_pose_estimated = True
            return previous, heading, True
        await asyncio.sleep(.10)
    if not seated:
        await game.browser.input.release()
        await stop_if_account_in_use(game, await game.texts(NOTICE_REGION))
        await safe_abort(game, "overworld_v2_driver_hud_lost", "仪表及驾驶操作提示均未确认", position=previous)
    await game.browser.input.key_up("w")
    missing = "车位" if point is None else "黄色箭头朝向"
    await _brake_to_rest(game, "Space")
    if (_can_read_recovery_map(game)
            and (getattr(game, "gate_entry_anchored", False) or _gate_location_confirmed(game, previous))):
        point, heading = await _gate_map_fix(game, phase="recovery")
        if not (_mapped_inside_entrance(point) or _on_southern_access_road(point) or _straddles_gate(point)):
            await safe_abort(game, "overworld_v2_gate_pose_lost", "恢复地图所示车位超出南门可行驶范围",
                             position=point, state={"heading": heading}, capture_map=True)
        game.gate_pose_relocated = True
        game.gate_pose_source = "recovery_map"
        game.gate_speed_band = "zero"
        return point, heading, True
    if _on_southern_access_road(previous) and distance(previous, GATE) > GATE_ACCESS_ROAD_DEPTH:
        reads = getattr(game, "gate_map_reads", {})
        if "road" in reads or "entry" in reads or getattr(game, "gate_entry_anchored", False):
            point, heading = await _recover_stopped_road_pose(game, previous)
        else:
            game.ctx.log(f"公路小地图未确认{missing}，已刹停补读公路大地图")
            point, heading = await _gate_map_fix(game, phase="road")
            if not _on_southern_access_road(point):
                await safe_abort(game, "overworld_v2_gate_reposition_area", "重新定位后不在南门公路续跑范围",
                                 position=point, state={"heading": heading}, capture_map=True)
        if point is not None:
            game.gate_pose_relocated = True
            game.gate_pose_source = "road_relocated"
            game.gate_speed_band = "zero"
            return point, heading, True
    await safe_abort(game, "overworld_v2_gate_pose_lost", f"小地图未确认{missing}，已停稳留图",
                     position=previous, capture_map=True)


def _on_southern_access_road(point):
    return (.12 <= point[0] <= .74 and point[1] >= GATE[1]
            and distance(point, GATE) <= GATE_REPOSITION_ROAD_DISTANCE)


async def _recover_stopped_road_pose(game, previous):
    """Retry the local road match while stationary without spending another map opening."""
    candidate = None
    for _ in range(4):
        pixels = reference(await game.frame(fresh=True))
        yaw = arrow(pixels, (156, 138))
        point = vehicle_landmark_fix(pixels) or vehicle_minimap_fix(pixels, previous)
        if (yaw is not None and point is not None and stopped_police_meter(pixels)
                and _on_southern_access_road(point) and distance(previous, point) <= .10):
            heading = (math.degrees(yaw) + getattr(game, "gate_heading_bias", 0.)) % 360
            if (candidate is not None and distance(candidate[0], point) <= .018
                    and abs(angle_diff_deg(candidate[1], heading)) <= 8.):
                game.gate_previous_mini = _driving_minimap(pixels)
                game.gate_last_fix_at = time.monotonic()
                game.gate_road_motion = point, heading, game.gate_last_fix_at, game.gate_last_fix_at
                game.gate_pose_estimated = False
                game.gate_speed_band = "zero"
                game.ctx.log("停车后两帧小地图确认公路车位，继续驶向南门")
                return point, heading
            candidate = point, heading
        else:
            candidate = None
        await asyncio.sleep(.10)
    return None, None


def _crossed_south_gate(before, after):
    """A fast sample can span the gate without either fix landing in the doorway."""
    if before[1] < GATE[1] or after[1] >= GATE[1]:
        return False
    fraction = (before[1] - GATE[1]) / (before[1] - after[1])
    crossing_x = before[0] + fraction * (after[0] - before[0])
    return abs(crossing_x - GATE[0]) < GATE_HALF_WIDTH


def _mapped_inside_entrance(point):
    """Require enough clearance for the rear of the car to pass the gate."""
    return INNER_FORK[1] - .10 <= point[1] <= GATE[1] - GATE_INSIDE_DEPTH and abs(point[0] - GATE[0]) <= .080


async def _confirm_relocated_gate_crossing(game, point, heading, on_crossing):
    entry = getattr(game, "gate_entry_fix", None)
    launch = getattr(game, "gate_last_safe_launch", None)
    candidates = [launch, (entry["position"], entry["heading"]) if entry else None]
    start = next((pose for pose in candidates if pose and _crossed_south_gate(pose[0], point)), None)
    if start is None or not _mapped_inside_entrance(point):
        await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "恢复地图确认车在门内，但缺少可核对的过门起点",
                         position=point, state={"heading": heading}, capture_map=True)
    recovery = getattr(game, "gate_recovery_fix", None) or {}
    crossing = {"from": start[0], "launch_heading": start[1], "to": point, "at": time.monotonic(),
                "position_source": "recovery_map", "fast_entry_verified": False, "fastest_speed_band": None,
                "map_evidence": recovery.get("map_evidence"),
                "evidence": await game.capture_evidence(f"police_crossing_recovered_{time.time_ns()}", fresh=True, required=True)}
    if on_crossing is not None:
        on_crossing(crossing)
    game.ctx.log(f"恢复地图已核对整车进门，车位 {point[0]:.4f},{point[1]:.4f}，继续门内停车")
    return crossing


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


def _in_gate_recovery_area(point):
    return (-GATE_INSIDE_DEPTH < point[1] - GATE[1] <= GATE_REVERSE_DEPTH
            and abs(point[0] - GATE[0]) <= .13)


def _straddles_gate(point):
    return GATE[1] - GATE_INSIDE_DEPTH < point[1] < GATE[1] and abs(point[0] - GATE[0]) < GATE_HALF_WIDTH


def _can_finish_gate_line(point, heading):
    return (_has_gate_line(point, heading)
            or (_straddles_gate(point) and abs(angle_diff_deg(0., heading)) <= 42.))


def _gate_stop_line(point, heading):
    distance_to_parking = point[1] - TARGET[1]
    if distance_to_parking <= .10 and abs(angle_diff_deg(0., heading)) <= 12.:
        projected_x = point[0] + distance_to_parking * math.tan(math.radians(heading))
        if abs(projected_x - TARGET[0]) <= .014:
            return TARGET[1] + .009
    return GATE[1] - GATE_INSIDE_DEPTH


def _at_fork(point):
    if in_parking_area(point):
        return True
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


def _inside_lane_turn(point, heading):
    """Keep north in the parking lane and trim slowly toward its center."""
    if on_entry_line(point, heading):
        return 0.
    desired = math.degrees(math.atan2(TARGET[0] - point[0], .075))
    return angle_diff_deg(max(-10., min(10., desired)), heading)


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


async def _stop_for_parking(game, point, heading):
    zero_frames = 0
    for _ in range(8):
        await game.browser.input.hold("Space", .38)
        pixels = reference(await game.frame(fresh=True))
        zero_frames = zero_frames + 1 if stopped_police_meter(pixels) else 0
        if zero_frames >= 2:
            return
    await safe_abort(game, "overworld_v2_gate_stop", "门内停车交接未确认零速仪表",
                     position=point, state={"heading": heading, "speed": cruiser_speed_band(pixels)})


async def _back_away(game, obstacle, heading):
    """Back a short measured distance, with a hard limit on time holding S."""
    ctl = game.browser.input
    yaw = math.radians(heading)
    held = 0.
    clearance = 0.
    point = obstacle
    while held < 3. and clearance < .020:
        duration = min(.50, 3. - held)
        await ctl.hold("s", duration)
        held += duration
        if getattr(game, "gate_entry_anchored", False):
            fix, _, _ = await _read_gate_pose(game, point)
        else:
            pixels = reference(await game.frame(fresh=True))
            fix = vehicle_landmark_fix(pixels) or vehicle_minimap_fix(pixels, obstacle)
        if fix is not None and distance(obstacle, fix) <= .12:
            point = fix
            clearance = (obstacle[0] - fix[0]) * math.sin(yaw) + (fix[1] - obstacle[1]) * math.cos(yaw)
    await _brake_to_rest(game, "Space")
    game.ctx.log(f"倒车给 S {held:.2f} 秒，测得后移 {clearance:.3f} 地图单位，已松刹车")
    return point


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
    if (side is None or not .041 <= depth <= GATE_ENTRY_CALIBRATION_DEPTH or abs(point[0] - SOUTH_GATE_ROAD_CENTER[0]) > .068
            or abs(error) > 38.):
        return point, heading, False
    await pulse_throttle(game, .55 if fine_left else .74, 0., steer_key=side,
                         steer_seconds=.38 if fine_left else .68)
    await _brake_to_rest(game, "Space")
    fix, yaw = await _stopped_gate_pose(game, point, allow_missing=True)
    if fix is None:
        return point, heading, False
    game.ctx.log(f"南门短距离前摆 {side.upper()}，车位 {fix[0]:.3f},{fix[1]:.3f}，车头 {yaw:.0f}°")
    return fix, yaw, True


async def _recover_gate_line(game, point, heading, alignment, *, wall_side=None):
    ctl = game.browser.input
    before_image = await game.capture_evidence(f"police_gate_align_before_{time.time_ns()}", fresh=False, required=True)
    enough_pose = False
    first_alignment = len(alignment)
    reverse_start = point
    reverse_travel = GATE_REVERSE_TRAVEL + max(0., GATE[1] - point[1])
    reverse_depth = max(GATE_REVERSE_DEPTH, min(.080, point[1] - GATE[1] + .014))

    reverse_budget = GATE_PILLAR_REVERSE_SECONDS + GATE_REVERSE_SECONDS
    for attempt in range(2):
        before = point, heading
        in_doorway = _straddles_gate(point)
        if in_doorway and abs(angle_diff_deg(0., heading)) > 75.:
            await safe_abort(game, "overworld_v2_gate_alignment", "骑线车头角度过大，未确认安全回撤方向",
                             position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                             capture_map=True)
        if wall_side:
            side = wall_side if attempt == 0 else ("d" if wall_side == "a" else "a")
        else:
            side = None if in_doorway else _doorway_backing_steer(point, heading)
        reverse_limit = min(reverse_budget, GATE_PILLAR_REVERSE_SECONDS if in_doorway or (side and not _has_gate_line(point, heading))
                            else GATE_REVERSE_SECONDS)
        if wall_side:
            reverse_limit = min(reverse_budget, GATE_PILLAR_REVERSE_SECONDS if attempt == 0 else GATE_REVERSE_SECONDS)
        steer_limit = min(2.05, .55 + abs(_doorway_heading_error(point, heading)) / 34.) if side else 0.
        if wall_side:
            steer_limit = min(2.05, reverse_limit)
        elif point[1] - GATE[1] >= GATE_RUNUP_MIN:
            near_left_pillar = point[0] < .512 and point[1] - GATE[1] < GATE_REVERSE_DEPTH
            reverse_limit = min(reverse_limit, 2. if near_left_pillar else max(.75, steer_limit + .12))
        steering_done = asyncio.Event()
        steering = None
        fresh_position = fresh_heading = False
        reverse_moving = False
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
                    fix, yaw, seated = await _read_gate_pose(game, point, motion_only=True)
                    if not seated:
                        continue
                    reverse_moving |= getattr(game, "gate_speed_band", None) in GATE_CROSSING_RATE
                    if yaw is not None:
                        heading = yaw
                        fresh_heading = True
                    if fix is not None:
                        point = fix
                        fresh_position = distance(point, before[0]) >= .002
                    if wall_side:
                        moved_inward = abs(reverse_start[0] - GATE[0]) - abs(point[0] - GATE[0])
                        if attempt == 0 and moved_inward >= .012 and point[1] - reverse_start[1] >= .025:
                            break
                        if attempt == 1 and fresh_position and fresh_heading and abs(_doorway_heading_error(point, heading)) <= 7.:
                            break
                        continue
                    if fresh_position and fresh_heading and _centered_recovery_line(point, heading):
                        break
                    if fresh_position and (point[1] - GATE[1] >= reverse_depth
                                           or distance(point, reverse_start) >= reverse_travel):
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
        reverse_budget -= min(held, reverse_limit)
        await _brake_to_rest(game, "Space")
        model_distance = .006 * min(held, reverse_limit)**2
        back_from, back_heading = before
        mid_yaw = math.radians(back_heading + angle_diff_deg(heading, back_heading) / 2)
        expected = (back_from[0] - model_distance * math.sin(mid_yaw), back_from[1] + model_distance * math.cos(mid_yaw))
        fix, yaw = await _stopped_gate_pose(
            game, point, straight_heading=heading if not side else None, expected=expected, allow_missing=True,
        )
        if yaw is not None:
            heading, fresh_heading = yaw, True
        if fix is not None:
            point = fix
            fresh_position = distance(point, before[0]) >= .002
        source = getattr(game, "gate_pose_source", None) or "relative"
        backed = (back_from[0] - point[0]) * math.sin(mid_yaw) + (point[1] - back_from[1]) * math.cos(mid_yaw)
        if (reverse_moving and (fresh_heading or not side) and source == "relative"
                and .006 <= model_distance <= .040 and backed < model_distance * .45 and _near_gate_area(expected)):
            point, source = expected, "odometry"
            fresh_position = True
            fresh_heading = fresh_heading or side is None
            if fix is None:
                game.gate_previous_mini = _driving_minimap(reference(await game.frame(fresh=True)))
                game.gate_last_fix_at = time.monotonic()

        enough_pose = fresh_position and fresh_heading
        alignment.append({"from": before[0], "from_heading": before[1], "to": point, "to_heading": heading,
                          "reverse_held_seconds": held, "steer": side, "position_source": source})
        game.ctx.log(f"门口短倒第 {attempt + 1} 次，S+{side or '直退'} {held:.2f} 秒，"
                     f"已刹停，车位 {point[0]:.3f},{point[1]:.3f}，车头 {heading:.0f}°，依据 {source}")
        if wall_side:
            continue
        if enough_pose and not _centered_recovery_line(point, heading):
            point, heading, trimmed = await _trim_gate_runup(game, point, heading)
            if trimmed:
                alignment[-1]["forward_trim"] = {"position": point, "heading": heading}
        if enough_pose and _centered_recovery_line(point, heading):
            break
        if reverse_budget <= 0 or (fresh_position and (
            point[1] - GATE[1] >= reverse_depth
            or distance(point, reverse_start) >= reverse_travel
        )):
            break
    if not wall_side and (not enough_pose or not _centered_recovery_line(point, heading)):
        game.ctx.log("短倒已结束，停车复核相对位置和门洞方向")
        fix, yaw = await _stopped_gate_pose(game, point, allow_missing=True)
        if fix is not None:
            point, heading = fix, yaw
            alignment[-1].update(to=point, to_heading=heading)
    if not wall_side and not _centered_recovery_line(point, heading):
        point, heading, trimmed = await _trim_gate_runup(game, point, heading)
        if trimmed:
            alignment[-1]["forward_trim"] = {"position": point, "heading": heading}
    alignment[first_alignment]["before_evidence"] = before_image
    alignment[-1]["after_evidence"] = await game.capture_evidence(
        f"police_gate_align_after_{time.time_ns()}", fresh=True, required=True,
    )
    if wall_side:
        moved_inward = abs(reverse_start[0] - GATE[0]) - abs(point[0] - GATE[0])
        if moved_inward < .006 or point[1] - reverse_start[1] < .014 or not fresh_heading:
            await safe_abort(game, "overworld_v2_gate_wall_restage", "倒车后未确认向门洞横移并退到有余量的土路",
                             position=point, state={"heading": heading, "alignment": alignment}, capture_map=True)
    elif not _centered_recovery_line(point, heading):
        await safe_abort(game, "overworld_v2_gate_alignment", "短倒并刹停后仍未确认门洞方向",
                         position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                         capture_map=True)

    return point, heading


async def _align_and_cross(game, *, initial_pose=None, blocked=False, on_crossing=None, retries=2):
    """Use an already clear doorway line and recover only after a failed entry."""
    game.gate_drive_stage = "南门过门"
    ctl = game.browser.input
    if initial_pose is None:
        if getattr(game, "gate_entry_anchored", False):
            await safe_abort(game, "overworld_v2_gate_pose_lost", "未提供门前大地图锚定后的相对位置",
                             capture_map=True)
        await _brake_to_rest(game, "Space")
        point, heading = await _gate_map_fix(game)
        if _mapped_inside_entrance(point):
            await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "停车定位发现车辆尚未摆正便驶入营地",
                             position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
    else:
        point, heading = initial_pose
    if _mapped_inside_entrance(point):
        return point, heading, None, []
    blocked = blocked or _straddles_gate(point)
    if not blocked and not _has_gate_line(point, heading):
        return point, heading, None, []

    alignment = []
    speed_rank = {"10-19": 1, "20+": 2}
    forward_motion = LongitudinalMotion(getattr(game, "gate_brake_decelerations", None))
    while True:
        if blocked:
            point, heading = await _recover_gate_line(game, point, heading, alignment)
        launch, launch_heading = point, heading
        if _has_gate_line(launch, launch_heading):
            game.gate_last_safe_launch = launch, launch_heading
        crossing_speed = crossing_kmh = fastest = speed_frame = crossing_speed_frame = None
        missing_meter = missed_line = zero_samples = 0
        line_crossed = _straddles_gate(launch)
        stopped_by = "加速窗口结束"
        stalled_origin = point
        travel_anchor, travel_heading = point, heading
        last_speed = "unknown"
        started = time.monotonic()
        last_progress_at = started
        if getattr(game, "police_first_gas_at", None) is None:
            game.police_first_gas_at = started
        initial_speed = getattr(game, "gate_speed_band", "unknown")
        stop_y = _gate_stop_line(point, heading)
        initial_kmh = 0 if initial_speed == "zero" else getattr(getattr(game, "gate_speed_sample", None), "kmh", None)
        forward_motion.observe(SpeedSample(started, point, heading, initial_speed, initial_kmh))
        game.ctx.log(f"车头延长线可通过南门，车头 {heading:.1f}°，距门线 {point[1] - GATE[1]:.3f}，开始连续直行")
        game.last_parked_world_map = None
        try:
            await ctl.key_down("w")
            async with asyncio.timeout(GATE_RUNUP_MAX_SECONDS):
                await asyncio.sleep(.55)
                while True:
                    fix, yaw, seated = await _read_gate_pose(
                        game, point, use_drive_help=missing_meter >= 2, motion_only=True,
                    )
                    if not seated:
                        missing_meter += 1
                        if missing_meter >= 3 and time.monotonic() - started >= 1.2:
                            stopped_by = "驾驶仪表持续不可见"
                            break
                        await asyncio.sleep(.12)
                        continue
                    missing_meter = 0
                    speed = getattr(game, "gate_speed_band", "unknown")
                    last_speed = speed
                    observation = getattr(game, "gate_speed_sample", None)
                    tracked_fix = fix if not getattr(game, "gate_pose_estimated", False) else None
                    if observation is None or observation.point != tracked_fix:
                        observation = SpeedSample(time.monotonic(), tracked_fix, yaw, speed)
                    forward_motion.observe(observation)
                    if speed_rank.get(speed, 0) > speed_rank.get(fastest, 0):
                        fastest, speed_frame = speed, await game.frame(fresh=False)
                    out_of_line = False
                    if tracked_fix is not None:
                        if not line_crossed and _crossed_south_gate(point, tracked_fix):
                            line_crossed = True
                            crossing_speed, crossing_kmh = speed, observation.kmh
                            crossing_speed_frame = await game.frame(fresh=False)
                        point = tracked_fix
                        lead = forward_motion.braking_lead()
                        if line_crossed and point[1] <= stop_y + lead and _mapped_inside_entrance(point):
                            stopped_by = "已完全过门，按实测速度提前收油" if point[1] > stop_y else "小地图显示整车过门"
                            break
                        intercept = _gate_intercept(point, yaw if yaw is not None else heading)
                        out_of_line = intercept is not None and abs(intercept) > GATE_HALF_WIDTH
                    off_axis = out_of_line or (yaw is not None and abs(angle_diff_deg(heading, yaw)) > 16.)
                    missed_line = missed_line + 1 if off_axis else 0
                    if missed_line >= 2 and speed != "zero":
                        stopped_by = "新画面连续显示偏出门洞"
                        break
                    if not off_axis and tracked_fix is not None and tracked_fix[1] <= travel_anchor[1] - .0015:
                        travel_anchor = tracked_fix
                        travel_heading = yaw if yaw is not None else travel_heading
                        last_progress_at = time.monotonic()
                    if speed == "zero" and distance(point, stalled_origin) <= .006:
                        zero_samples += 1
                    else:
                        stalled_origin = point
                        zero_samples = 0
                    if zero_samples >= 3 and time.monotonic() - started >= 1.2:
                        stopped_by = "持续给油但车辆无位移"
                        break
                    if time.monotonic() - last_progress_at >= (1.9 if travel_anchor == launch else .85):
                        stopped_by = "未确认继续向前推进，收油制动"
                        break
                    await asyncio.sleep(.08)
        except TimeoutError:
            pass
        finally:
            await ctl.key_up("w")
        crossed_at = time.monotonic()
        end_observation = forward_motion.sample
        end_kmh = end_observation.kmh if end_observation is not None else None
        end_position = end_observation.point if end_observation is not None else None
        forward_motion.record("power", started, crossed_at, launch, end_position,
                              start_speed=initial_kmh, end_speed=end_kmh)
        brake_at = time.monotonic()
        forward_motion.record("coast", crossed_at, brake_at, None, None)
        await _brake_to_rest(game, "Space")
        braked_at = time.monotonic()
        fix, yaw = await _stopped_gate_pose(
            game, point, straight_heading=travel_heading, expected=travel_anchor, allow_missing=True,
        )
        measured_brake = (end_observation is not None and end_position is not None and fix is not None
                          and yaw is not None and end_observation.heading is not None
                          and 0. <= brake_at - end_observation.at <= .30
                          and abs(fix[0] - end_position[0]) <= .007 and fix[1] < end_position[1]
                          and abs(angle_diff_deg(yaw, end_observation.heading)) <= 8.)
        forward_motion.record("brake", brake_at, braked_at, end_position, fix, start_speed=end_kmh, end_speed=0,
                              start_rate=forward_motion.rate if measured_brake else None, end_rate=0.)
        point, heading = (fix, yaw) if fix is not None else (point, travel_heading)
        position_source = "minimap"
        if fix is not None and _mapped_inside_entrance(point) and (line_crossed or _crossed_south_gate(launch, point)):
            break
        stalled = zero_samples >= 3 and distance(stalled_origin, point) <= .010
        if (fix is None or line_crossed or (not stalled and last_speed in GATE_CROSSING_RATE)) and _can_read_recovery_map(game):
            point, heading = await _gate_map_fix(game, phase="recovery")
            fix = point
            position_source = "recovery_map"
            if _mapped_inside_entrance(point) and (line_crossed or _crossed_south_gate(launch, point)):
                break
            stalled = zero_samples >= 3 and distance(stalled_origin, point) <= .010
            if (_on_southern_access_road(point)
                    and (not _in_gate_recovery_area(point) or (not stalled and not _can_finish_gate_line(point, heading)))):
                return point, heading, None, alignment
        can_continue = launch[1] - point[1] >= .006 and _can_finish_gate_line(point, heading)
        if fix is None or retries <= 0 or not _in_gate_recovery_area(point) or not (stalled or can_continue):
            await safe_abort(game, "overworld_v2_gate_crossing_unconfirmed", "直行后未确认整车通过南门",
                             position=point, state={"heading": heading, "speed": fastest, "alignment": alignment,
                                                    "stopped_by": stopped_by, "motion": forward_motion.report()},
                             capture_map=True)
        retries -= 1
        blocked = stalled
        if blocked:
            game.ctx.log("确认持续给油无位移，回撤后重新对准门洞")
        else:
            game.ctx.log("停稳后地图确认车辆已有进展且门洞方向通畅，沿现有方向继续过门")

    seat_at = getattr(game, "police_seated_at", None)
    crossing = {"from": launch, "launch_heading": launch_heading, "to": point, "at": crossed_at, "speed_band": crossing_speed,
                "speed_kmh": crossing_kmh, "position_source": position_source, "fastest_speed_band": fastest,
                "fast_entry_verified": crossing_speed == "20+",
                "throttle_seconds": round(crossed_at - started, 3), "throttle_stop": stopped_by,
                "motion": forward_motion.report(),
                "seat_to_gate_seconds": round(crossed_at - seat_at, 3) if seat_at else None,
                "evidence": await game.capture_evidence(f"police_crossing_{time.time_ns()}", fresh=True, required=True)}
    if crossing_speed_frame is not None or speed_frame is not None:
        crossing["speed_evidence"] = await game.capture_evidence(
            f"police_gate_speed_{time.time_ns()}",
            frame=crossing_speed_frame if crossing_speed_frame is not None else speed_frame, required=True,
        )
    if position_source == "recovery_map":
        recovery = getattr(game, "gate_recovery_fix", None) or {}
        crossing["map_evidence"] = recovery.get("map_evidence")
    if on_crossing is not None:
        on_crossing(crossing)
    game.ctx.log(f"已确认整车通过南门，进门最高读取速度档 {fastest or '未达到 10+'}")
    return point, heading, crossing, alignment


@limit_gate_map_reads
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
    game.gate_entry_anchored = False
    game.gate_map_anchored = False
    game.gate_motion_only = False
    game.gate_doorway_hint = None
    game.gate_road_motion = None
    game.gate_speed_sample = None
    game.gate_brake_decelerations = []
    road_motion = LongitudinalMotion(game.gate_brake_decelerations)
    game.gate_pose_relocated = False
    game.gate_last_safe_launch = None
    game.gate_recovery_fix = None
    game.gate_fork_offset = None
    road_recoveries = 0
    wall_restages = 0
    gate_trims = 0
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
    game.gate_previous_mini = None
    if reposition_gate:
        await _brake_to_rest(game, "Space")
        marker = south_gate_landmark_position(initial)
        phase = "entry" if marker is not None and _near_gate_area(marker) else "road"
        pose = await _gate_map_fix(game, phase=phase)
    elif anchor is None:
        pose = _roadside_pose(initial)
    else:
        (origin, heading), parked_mini, game.gate_heading_bias = anchor
        mini = cv2.cvtColor(initial[50:226,68:244], cv2.COLOR_BGR2GRAY)
        step = _checkpoint_motion(parked_mini, mini)
        driver_yaw = math.radians(heading)
        if step is not None and step[0] * math.sin(driver_yaw) - step[1] * math.cos(driver_yaw) < -.004:
            step = None
        point = origin if step is None else tuple(float(a+b) for a,b in zip(origin,step))
        game.gate_previous_mini = mini
        yaw = arrow(initial, (156, 138))
        if yaw is not None:
            heading = (math.degrees(yaw) + game.gate_heading_bias) % 360
        pose = point, heading
    if pose is None:
        await safe_abort(game, "overworld_v2_gate_start", "未确认入口公路的小地图起点", capture_map=True)
    point, heading = pose
    if not reposition_gate and _near_gate_area(point):
        landmark = south_gate_landmark_position(initial)
        if landmark is not None and _near_gate_area(landmark) and distance(point, landmark) <= .065:
            point = landmark
            game.gate_doorway_hint = time.monotonic(), point
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1):
        await safe_abort(game, "overworld_v2_gate_start", "当前车辆位于公路进营路线之外", position=point)
    game.gate_speed_band = "zero" if reposition_gate else cruiser_speed_band(initial)
    turning_south = getattr(game, "gate_departure_turn_south", False) or needs_southern_turn(point, heading)
    game.gate_departure_turn_south = False
    if turning_south:
        game.ctx.log("车头朝赛旗西侧，先在公路南侧低速调头，避开北侧帐篷")
    pylon_bypass = _pylon_bypass(point)
    if pylon_bypass is not None:
        game.ctx.log("直线会经过公路旁铁塔，先走铁塔西侧再接入口")
    game.gate_last_fix_at = time.monotonic()
    if anchor is not None and not reposition_gate:
        game.gate_road_motion = point, heading, game.gate_last_fix_at, game.gate_last_fix_at
    if not game.gate_entry_anchored and _mapped_inside_entrance(point) and _gate_location_confirmed(game, point):
        await _brake_to_rest(game, "Space")
        point, heading = await _gate_map_fix(game)
    passed_gate = game.gate_entry_anchored and _mapped_inside_entrance(point)
    crossing = None
    if reposition_gate and not passed_gate:
        clear_line = _has_gate_line(point, heading)
        straddling = _straddles_gate(point)
        if not straddling and not _on_southern_access_road(point):
            await safe_abort(game, "overworld_v2_gate_reposition_area", "当前车辆超出南门现场续跑范围",
                             position=point, state={"heading": heading}, capture_map=True)
        if game.gate_entry_anchored and (clear_line or straddling):
            point, heading, crossing, alignment = await _align_and_cross(
                game, initial_pose=(point, heading), blocked=straddling, on_crossing=on_crossing,
            )
            passed_gate = crossing is not None or _mapped_inside_entrance(point)
            alignment_seconds = round(time.monotonic() - alignment_start, 2)
    game.gate_pose_estimated = False
    powered = False
    fast_turn_samples = 0
    last_doorway_check = None
    approach_deadline = time.monotonic() + 115.
    try:
        while time.monotonic() < approach_deadline:
            game.gate_drive_stage = "门内停车" if passed_gate else ("公路南侧调头" if turning_south else "入口土路")
            estimated = game.gate_pose_estimated
            game.gate_pose_estimated = False
            if passed_gate and not estimated and point[1] <= GATE[1] - GATE_INSIDE_DEPTH:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not (crossing and crossing.get("position_source") in ("minimap", "recovery_map") and crossing.get("to") == point):
                    await _stop_for_parking(game, point, heading)
                    point, heading = await _stopped_gate_pose(game, point)
                point, heading, parking_moves = await align_parking(game, tracked_pose=(point, heading))
                game.ctx.log(f"警车已在门内红框停稳，车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°")
                evidence = await game.capture_evidence(f"police_fixed_gate_{time.time_ns()}", fresh=True, required=True)
                parked_map = getattr(game, "last_parked_world_map", None)
                map_evidence = (await game.capture_evidence(f"police_gate_map_{time.time_ns()}", frame=parked_map[2])
                                if parked_map and distance(point, parked_map[1]) <= .003 else None)
                return {"gate": point, "heading": heading, "fixes": fixes, "evidence": evidence,
                        "parking_moves": parking_moves, "road_motion": road_motion.report(),
                        "map_evidence": map_evidence,
                        "crossing": crossing, "stopped": True, "stopped_at": time.monotonic(),
                        "alignment_seconds": alignment_seconds, "alignment": alignment,
                        "gate_recovery_fix": game.gate_recovery_fix}
            ahead = point[1] - GATE[1]
            doorway_confirmed = _gate_location_confirmed(game, point)
            calibrated_now = False
            if (not passed_gate and not game.gate_entry_anchored and doorway_confirmed
                    and _near_gate_area(point) and ahead <= GATE_ENTRY_CALIBRATION_DEPTH):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                point, heading = await _gate_map_fix(game)
                if _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "门前校准发现车辆提前进入营地",
                                     position=point, state={"heading": heading}, capture_map=True)
                if not game.gate_entry_anchored:
                    continue
                calibrated_now, estimated, doorway_confirmed = True, False, True
                ahead = point[1] - GATE[1]
            wall_side = _wall_restage_side(point, heading) if game.gate_entry_anchored else None
            if not passed_gate and wall_side is not None:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not calibrated_now:
                    await _brake_to_rest(game, "Space")
                if estimated:
                    point, heading = await _stopped_gate_pose(game, point)
                    wall_side = _wall_restage_side(point, heading)
                    if wall_side is None:
                        continue
                if wall_restages >= 2:
                    await safe_abort(game, "overworld_v2_gate_wall_restage", "两次回撤后仍在门墙外侧",
                                     position=point, state={"heading": heading, "alignment": alignment}, capture_map=True)
                wall_restages += 1
                point, heading = await _recover_gate_line(game, point, heading, alignment, wall_side=wall_side)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                continue
            opens_into_gate = doorway_confirmed and not estimated and _has_gate_line(point, heading)
            if (opens_into_gate and not calibrated_now and fixes and game.gate_speed_band == "20+"
                    and abs(angle_diff_deg(0., heading)) >= 29. and abs(fixes[-1]["yaw_change"]) >= 6.):
                opens_into_gate = _has_gate_line(point, heading + .65 * fixes[-1]["yaw_change"])
            near_gate_with_stale_pose = estimated and distance(point, GATE) <= .11
            lost_near_gate = (doorway_confirmed and not game.gate_entry_anchored and near_gate_with_stale_pose
                              and distance(point, GATE) <= .085
                              and (last_doorway_check is None or time.monotonic() - last_doorway_check >= 3.))
            straddling = doorway_confirmed and not estimated and _straddles_gate(point)
            must_restage = (game.gate_entry_anchored and not estimated and not opens_into_gate
                            and not straddling and _in_gate_recovery_area(point))
            if not passed_gate and (opens_into_gate or lost_near_gate or straddling or must_restage):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not game.gate_entry_anchored:
                    await _brake_to_rest(game, "Space")
                    point, heading = await _gate_map_fix(game)
                    if _mapped_inside_entrance(point):
                        await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "首次定位发现车辆提前进入营地",
                                         position=point, state={"heading": heading}, capture_map=True)
                    if not _near_gate_area(point):
                        game.ctx.log("大地图确认尚在门前土路，继续沿道路定位驶向南门")
                        continue
                elif not opens_into_gate and not calibrated_now:
                    await _brake_to_rest(game, "Space")
                    point, heading = await _stopped_gate_pose(game, point)
                point, heading, crossing, corrections = await _align_and_cross(
                    game, initial_pose=(point, heading), blocked=must_restage, on_crossing=on_crossing,
                )
                alignment.extend(corrections)
                if lost_near_gate:
                    last_doorway_check = time.monotonic()
                passed_gate = crossing is not None or _mapped_inside_entrance(point)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                if passed_gate:
                    alignment_seconds = round(time.monotonic() - alignment_start, 2)
                continue
            if (not passed_gate and game.gate_entry_anchored and not estimated and gate_trims < 2
                    and GATE_REVERSE_DEPTH < ahead <= GATE_ENTRY_CALIBRATION_DEPTH
                    and abs(_doorway_heading_error(point, heading)) <= 38.):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not calibrated_now:
                    await _brake_to_rest(game, "Space")
                gate_trims += 1
                before = point, heading
                point, heading, trimmed = await _trim_gate_runup(game, point, heading)
                if trimmed:
                    alignment.append({"from": before[0], "from_heading": before[1], "forward_trim": {
                        "position": point, "heading": heading,
                    }})
                    continue
            intercept = None if passed_gate else _gate_intercept(point, heading)
            target = TARGET if passed_gate else _approach_target(point, game.gate_speed_band == "20+")
            if not passed_gate and 0. < ahead <= GATE_ACCESS_ROAD_DEPTH:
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
            if passed_gate:
                delta = _inside_lane_turn(point, heading)
            else:
                delta = -90. if turning_south else angle_diff_deg(bearing_deg(point, target), heading)
            old_heading = heading
            speed = game.gate_speed_band
            side, steer_time = forward_steering(delta)
            if (not passed_gate and not estimated and .055 <= ahead <= .17
                    and point[0] > .534 and delta < -8.):
                steer_time = max(steer_time, .32)
            if estimated:
                if not passed_gate and distance(point, GATE) < .11:
                    # Use the fresh arrow to trim heading while the gate marker overlaps it.
                    steer_time = min(steer_time, .12)
                else:
                    side, steer_time = None, 0.
            started = time.monotonic()
            light_brake = False
            action = None
            current_speed = None
            observed_start_rate = road_motion.rate
            if passed_gate:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if speed == "20+":
                    await ctl.hold("Space", .24)
                    throttle = 0.
                else:
                    throttle = .28 if speed in ("zero", "1-9", "unknown") and not estimated else 0.
                    if speed == "zero" and not estimated and side is None:
                        throttle = .90
                    if throttle:
                        await pulse_throttle(game, throttle, 0, steer_key=side, steer_seconds=min(.18, steer_time))
                    elif side:
                        await ctl.hold(side, min(.18, steer_time))
                    else:
                        await asyncio.sleep(.16)
            else:
                fast_turn_samples = fast_turn_samples + 1 if speed == "20+" and abs(delta) >= 40. else 0
                current_speed = road_motion.sample
                if current_speed is None or current_speed.band != speed:
                    current_speed = SpeedSample(started, point, heading, speed)
                action = road_action(current_speed, road_motion.rate, delta, powered=powered,
                                     cautious=turning_south or near_gate_with_stale_pose,
                                     fast_turn=fast_turn_samples >= 2)
                want_power = action == "power"
                throttle = 0.
                if want_power != powered:
                    if want_power:
                        await ctl.key_down("w")
                    else:
                        await ctl.key_up("w")
                    powered = want_power
                if action == "brake":
                    brake_at = time.monotonic()
                    await ctl.hold("Space", .20)
                    brake_ended = time.monotonic()
                    light_brake = True
                if side:
                    await ctl.hold(side, steer_time)
                else:
                    await asyncio.sleep(.16)
            previous = point
            point, heading, seated = await _gate_road_pose(game, previous)
            if not seated or point is None or heading is None:
                await safe_abort(game, "overworld_v2_gate_pose_lost", "进营途中丢失警车位置或驾驶状态", position=previous)
            if action is not None:
                tracked = point if not game.gate_pose_estimated and not game.gate_pose_relocated else None
                observed = getattr(game, "gate_speed_sample", None)
                if observed is None or observed.point != tracked:
                    observed = SpeedSample(time.monotonic(), tracked, heading, game.gate_speed_band)
                road_motion.observe(observed)
                if action == "brake":
                    measured_brake = (current_speed.point == previous and tracked is not None and not estimated
                                      and 0. <= brake_at - current_speed.at <= .25
                                      and 0. <= observed.at - brake_ended <= .18
                                      and abs(angle_diff_deg(heading, old_heading)) <= 8.)
                    road_motion.record("brake", brake_at, brake_ended,
                                       previous if measured_brake else None, tracked if measured_brake else None,
                                       start_speed=current_speed.kmh, end_speed=observed.kmh if measured_brake else None,
                                       start_rate=observed_start_rate if measured_brake else None,
                                       end_rate=road_motion.rate if measured_brake else None)
                    road_motion.record("coast", brake_ended, time.monotonic(), None, None)
                else:
                    road_motion.record(action, started, time.monotonic(), previous if not estimated else None, tracked,
                                       start_speed=current_speed.kmh, end_speed=observed.kmh, end_rate=road_motion.rate)
            if game.gate_pose_relocated:
                game.gate_pose_relocated = False
                powered = False
                stationary_origin = None
                stationary_samples = 0
                stationary_throttle = 0.
                fast_turn_samples = 0
                road_motion.last_pose = None
                road_motion.rate = None
                pylon_bypass = _pylon_bypass(point)
                detour_target = None
                source = getattr(game, "gate_pose_source", "road_relocated")
                fixes.append({"point": point, "heading": heading, "position_source": source, "yaw_change": 0.})
                if source == "recovery_map":
                    if _mapped_inside_entrance(point):
                        if not passed_gate:
                            crossing = await _confirm_relocated_gate_crossing(game, point, heading, on_crossing)
                        passed_gate = True
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    else:
                        passed_gate = False
                        crossing = None
                continue
            if (not passed_gate and not game.gate_pose_estimated and _mapped_inside_entrance(point)
                    and _gate_location_confirmed(game, point)):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                if game.gate_entry_anchored and _can_read_recovery_map(game):
                    point, heading = await _gate_map_fix(game, phase="recovery")
                    if _mapped_inside_entrance(point):
                        crossing = await _confirm_relocated_gate_crossing(game, point, heading, on_crossing)
                        passed_gate = True
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    continue
                if game.gate_entry_anchored:
                    point, heading = await _stopped_gate_pose(game, point)
                else:
                    point, heading = await _gate_map_fix(game)
                if _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "尚未摆正便驶过南门",
                                     position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
                continue
            yaw_change = angle_diff_deg(heading, old_heading)
            fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": target,
                          "projected_gate_offset": intercept, "steer": side, "yaw_change": round(yaw_change,1),
                          "control": action, "speed_kmh": current_speed.kmh if current_speed is not None else None})
            phase = "门内驶向停车区" if passed_gate else ("公路南侧调头" if turning_south else "入口土路")
            drive_action = "轻刹" if light_brake else ("给油" if powered or throttle else "收油")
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
                if passed_gate:
                    if not game.gate_pose_estimated and point[1] <= GATE[1] - GATE_INSIDE_DEPTH:
                        continue
                    await _stop_for_parking(game, point, heading)
                    await safe_abort(game, "overworld_v2_gate_inside_blocked", "门内车道持续给油后无位移，已停车留图",
                                     position=point, state={"heading": heading, "fixes": fixes}, capture_map=True)
                game.ctx.log(f"累计给油 {stationary_throttle:.2f} 秒，仪表仍为零且车位未动，开始倒车脱困")
                if powered:
                    await ctl.key_up("w")
                    powered = False
                obstacle = point
                if _in_gate_recovery_area(point) and _gate_location_confirmed(game, point):
                    await _brake_to_rest(game, "Space")
                    if game.gate_entry_anchored:
                        point, heading = await _stopped_gate_pose(game, point)
                    else:
                        point, heading = await _gate_map_fix(game)
                    point, heading, crossing, corrections = await _align_and_cross(
                        game, initial_pose=(point, heading), blocked=True, on_crossing=on_crossing,
                    )
                    alignment.extend(corrections)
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
                point = await _back_away(game, obstacle, heading)
                point, heading = await _stopped_gate_pose(game, point, motion_only=False)
                if _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "脱困定位发现车辆提前进入营地",
                                     position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
                if _straddles_gate(point):
                    continue
                target = pylon_bypass or _approach_target(point, False)
                if beside_roadside_tents(obstacle):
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
                     position=point, state={"heading": heading, "speed": game.gate_speed_band, "fixes": fixes,
                                            "road_motion": road_motion.report()})
