"""Drive through the south gate and stop at the target for the active recording."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable

import numpy as np

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER, vehicle_minimap_gray
from cloud_nte.game.modules.overworld.overworld_navigation import map_zoom_controls, reference
from cloud_nte.game.modules.overworld.overworld_patrol import arrow

from .departure import (
    GATE_HALF_WIDTH,
    TREE_STOP,
    _gate_intercept,
    approach_target,
    direct_gate_target,
    forward_steering,
)
from .parking import (
    ENTRANCE_STOP,
    ENTRANCE_STOP_RADIUS,
    GATE_INSIDE_DEPTH,
    ParkingTarget,
    align_parking,
    can_align_parking,
    in_parking_area,
    steering_move,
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
    stop_if_driver_in_danger,
    vehicle_map_fix,
)
from .vision import (
    cruiser_speed_band,
    detect_vehicle_hud,
    find_cruiser,
    gate_map_road_centerline,
    gate_minimap_straight_x,
    gate_minimap_translation,
    gate_post_correction,
    moving_gate_position,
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
GATE_DOORWAY_CENTER = (.516, GATE[1])
GATE_PILLAR_DEPTH = .014
GATE_PILLAR_CLEAR_X = (.512, .527)
GATE_REVERSE_DEPTH = .055
GATE_REVERSE_TRAVEL = .048
GATE_REVERSE_SECONDS = 1.18
GATE_PILLAR_REVERSE_SECONDS = 2.40
GATE_RUNUP_MIN = .035
GATE_LINE_DISTANCE = .13
GATE_APPROACH_COMMIT_DISTANCE = .085
GATE_ACCESS_ROAD_DEPTH = .16
GATE_ENTRY_CALIBRATION_DEPTH = .16
GATE_WALL_LATERAL = .025


async def _gate_map_fix(game, *, phase="entry"):
    game.gate_map_phase = phase
    try:
        point, heading = await vehicle_map_fix(game)
    finally:
        game.gate_map_phase = "driving"
    parked_map = getattr(game, "last_parked_world_map", None)
    if parked_map is not None and parked_map[1] == point and _near_gate_area(point):
        centerline = gate_map_road_centerline(reference(parked_map[2]))
        if centerline:
            game.gate_straight_centerline = centerline
            rows = sorted(centerline, key=lambda xy: xy[1])
            if rows[0][1] <= point[1] <= rows[-1][1]:
                road_x = float(np.interp(point[1], [p[1] for p in rows], [p[0] for p in rows]))
                game.ctx.log(f"门前直段中心 x={road_x:.4f}，警车横偏 {point[0]-road_x:+.4f}（东为正）")
    if phase in ("entry", "recovery", "alignment", "doorway"):
        evidence = (await game.capture_evidence(f"police_gate_{phase}_map_{time.time_ns()}", frame=parked_map[2])
                    if parked_map is not None and parked_map[1] == point else None)
        fix = {"position": point, "heading": heading, "map_evidence": evidence}
        if phase == "entry":
            game.gate_entry_fix = fix
        elif phase == "recovery":
            game.gate_recovery_fix = fix
        else:
            game.gate_alignment_map_fix = fix
    label = {"entry": "门前校准", "road": "公路补定位", "recovery": "失位恢复", "runup": "移入门道后",
             "alignment": "调位复核", "doorway": "直行前车身对线"}[phase]
    game.ctx.log(f"{label}大地图，车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°，距门 {distance(point, GATE):.3f}")
    await _anchor_gate_pose(game, point, heading)
    game.gate_map_anchored = True
    in_gate_area = _near_gate_area(point)
    entry_already_anchored = getattr(game, "gate_entry_anchored", False)
    game.gate_entry_anchored = in_gate_area if phase == "entry" else entry_already_anchored or (phase == "recovery" and in_gate_area)
    game.gate_motion_only = game.gate_entry_anchored and in_gate_area
    if in_gate_area:
        game.gate_doorway_hint = time.monotonic(), point
    if not game.gate_motion_only:
        sampled_at = time.monotonic()
        game.gate_road_motion = point, heading, sampled_at, sampled_at
    return point, heading


def _can_read_recovery_map(game):
    reads = getattr(game, "gate_map_reads", {})
    return getattr(game, "gate_map_phase", None) == "driving" and "recovery" not in reads and "final" not in reads


def _runup_distance(point, heading):
    """Distance along the present heading to the outside edge of the northbound lane."""
    depth = point[1] - GATE[1]
    lateral = point[0] - GATE_DOORWAY_CENTER[0]
    yaw = math.radians(heading)
    if not .055 <= depth <= .13 or abs(lateral) <= .010 or lateral * math.sin(yaw) >= 0:
        return None
    if not .25 <= abs(math.sin(yaw)) <= .85 or math.cos(yaw) <= 0:
        return None
    # Leave room for the forward turn to sweep the nose the last few pixels.
    travel = (abs(lateral) - .006) / abs(math.sin(yaw))
    if .008 <= travel <= .055 and depth - travel * math.cos(yaw) >= .032:
        return travel
    return None


async def _anchor_gate_pose(game, point, heading):
    game.gate_previous_mini = None
    game.gate_heading_bias = 0.
    game.gate_north_heading_bias = None
    for _ in range(5):
        pixels = reference(await game.frame(fresh=True))
        bearing = arrow(pixels, MINIMAP_ARROW_CENTER, refine_north=True)
        if bearing is not None:
            game.gate_north_heading_bias = angle_diff_deg(heading, math.degrees(bearing))
            _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (point, heading))
            break
        # The first frame after closing the world map can still hide the minimap.
        await asyncio.sleep(.15)
    else:
        _, game.gate_previous_mini, _ = launch_reference(pixels, (point, heading))
    mark = _gate_landmark(pixels)
    game.gate_landmark_reference = (mark[0], _pose_offset(point, mark[1])) if mark else None
    marker_pose = south_gate_landmark_position(pixels)
    game.gate_marker_offset = _pose_offset(point, marker_pose) if marker_pose is not None else None
    road = vehicle_minimap_fix(pixels, point, radius=.085, allow_low_contrast=True)
    game.gate_road_offset = _pose_offset(point, road) if road is not None else None
    game.gate_map_minimap_anchor = (point, _driving_minimap(pixels))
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
    if (GATE[1] - GATE_INSIDE_DEPTH <= point[1] <= GATE[1] + GATE_REVERSE_DEPTH
            and abs(lateral) > GATE_WALL_LATERAL and not _has_gate_line(point, heading)):
        return "a" if lateral > 0. else "d"
    return None


async def _read_gate_pose(game, point, *, use_drive_help=False, motion_only=False, expected=None, check_road=False,
                          road_bridge=False, frame=None):
    anchored = getattr(game, "gate_entry_anchored", False)
    gate_motion_only = getattr(game, "gate_motion_only", anchored) or motion_only
    if frame is None:
        frame = await game.frame(fresh=True)
    pixels = reference(frame)
    previous_mini = getattr(game, "gate_previous_mini", None)
    previous_road_motion = getattr(game, "gate_road_motion", None)
    game.gate_pose_source = None
    # This flag describes one frame. In motion-only mode a returned position
    # is measured from image features; yesterday's estimate must not mask it.
    game.gate_pose_estimated = False
    fix, yaw, seated = await read_vehicle_pose(
        game, last_position=point, use_drive_help=use_drive_help, motion_only=gate_motion_only,
        frame=frame, pose_change_limit=.065, road_bridge=road_bridge,
    )
    if not seated:
        return fix, yaw, seated
    await stop_if_driver_in_danger(game, frame, point)
    north_bias = getattr(game, "gate_north_heading_bias", None)
    if anchored and north_bias is not None and yaw is not None and abs(angle_diff_deg(0., yaw)) < 22.:
        refined = arrow(pixels, MINIMAP_ARROW_CENTER, refine_north=True)
        if refined is not None:
            yaw = (math.degrees(refined) + north_bias) % 360
    estimated = getattr(game, "gate_pose_estimated", False)
    landmark = south_gate_landmark_position(pixels)
    map_anchored = anchored or getattr(game, "gate_map_anchored", False)
    if map_anchored and landmark is not None:
        offset = getattr(game, "gate_marker_offset", None)
        landmark = tuple(a + b for a, b in zip(landmark, offset)) if offset is not None else None
    verified = landmark is not None and distance(point, landmark) <= (.035 if anchored else .065)
    paired = moving_gate_position(pixels) if road_bridge and not anchored and 1.12 < point[1] < 1.50 else None
    if road_bridge and not gate_motion_only and not map_anchored:
        previous_gate = getattr(game, "gate_unconfirmed_landmark", None)
        now = time.monotonic()
        game.gate_unconfirmed_landmark = None
        if (not verified and landmark is not None and point[1] <= 1.40
                and GATE[1] + .006 < landmark[1] <= 1.30 and distance(point, landmark) <= .23):
            game.gate_unconfirmed_landmark = now, landmark
            if previous_gate is not None and now - previous_gate[0] <= 1.8 and distance(landmark, previous_gate[1]) <= .05:
                verified = True
                game.ctx.log("两帧南门地标位置一致，已修正小地图累计位移")
    if paired is not None and distance(point, paired) <= (.050 if map_anchored else .15):
        fix, verified = paired, True
        game.gate_pose_source = "paired_landmarks"
    elif verified:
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
    map_anchor = getattr(game, "gate_map_minimap_anchor", None)
    if map_anchor is not None and (anchored or getattr(game, "gate_map_anchored", False)):
        anchor_point, anchor_image = map_anchor
        live_mini = _driving_minimap(pixels)
        motion = gate_minimap_translation(anchor_image, live_mini)
        if motion is not None:
            # Always reference the last parked world-map image. Integrating rounded
            # frame-to-frame pixels would lose slow movement during a turn.
            measured = tuple(x + dx for x, dx in zip(anchor_point, motion))
            if distance(point, measured) <= .075:
                fix, verified = measured, True
                game.gate_pose_source = "gate_road_texture"
        elif not verified:
            motion = _checkpoint_motion(anchor_image, live_mini, max_distance=.070)
            if motion is not None:
                anchored_point = tuple(float(x + dx) for x, dx in zip(anchor_point, motion))
                if distance(point, anchored_point) <= .028:
                    fix, verified = anchored_point, True
                    game.gate_pose_source = "map_anchor_motion"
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
    game.gate_lane_conflict = False
    if (fix is not None and _near_gate_area(fix) and GATE[1] <= fix[1] <= GATE[1]+.10
            and getattr(game, "gate_straight_centerline", ())
            and game.gate_pose_source not in ("gate_road_texture", "map_anchor_motion")):
        curve = game.gate_straight_centerline
        road_x = gate_minimap_straight_x(pixels, fix, curve)
        if road_x is not None:
            game.gate_lane_conflict = abs(road_x - fix[0]) > .025
            if not verified and not game.gate_lane_conflict:
                fix = road_x, fix[1]
                game.gate_pose_source = "gate_lane"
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
        if (seated and fix is not None and not getattr(game, "gate_pose_estimated", False)
                and (yaw is not None or straight_heading is not None)):
            return fix, yaw if yaw is not None else straight_heading
        await asyncio.sleep(.10)
    if allow_missing:
        return None, None
    if not motion_only and getattr(game, "gate_map_phase", None) == "driving":
        phase = "alignment" if _near_gate_area(point) else "road"
        fix, yaw = await _gate_map_fix(game, phase=phase)
        game.ctx.log("脱困后小地图未确认，已用停稳的大地图重新定位")
        return fix, yaw
    await safe_abort(game, "overworld_v2_gate_pose_lost", "停稳后未确认警车小地图相对位置或朝向",
                     position=point, capture_map=True)


def _road_fix_frozen(game, previous, point):
    """Detect a stationary map feature while the speedometer shows sustained travel."""
    sample = getattr(game, "gate_speed_sample", None)
    point = previous if point is None else point
    if (sample is None or sample.kmh is None or sample.kmh < 25
            or previous[1] < 1.30 or distance(previous, point) > .003):
        game.gate_frozen_road_sample = None
        return False
    prior = getattr(game, "gate_frozen_road_sample", None)
    if prior is None or distance(prior[1], point) > .004:
        game.gate_frozen_road_sample = sample.at, point
        return False
    return sample.at - prior[0] >= .6


async def _gate_road_pose(game, previous):
    # The south gate marker briefly sits under the arrow. Keep rolling from
    # the last fix during that transition while the arrow remains readable.
    pose_grace = 6. if distance(previous, GATE) < .11 else 2.
    for _ in range(4):
        anchored = getattr(game, "gate_entry_anchored", False)
        point, heading, seated = await _read_gate_pose(
            game, previous, use_drive_help=True, road_bridge=True, check_road=anchored,
        )
        if (not anchored and seated and getattr(game, "gate_map_phase", None) == "driving"
                and _road_fix_frozen(game, previous, point)):
            break
        stopped_estimate = (anchored and getattr(game, "gate_pose_estimated", False)
                            and getattr(game, "gate_speed_band", None) == "zero")
        if point is not None and heading is not None and seated and not stopped_estimate:
            return point, heading, seated
        if seated and anchored and getattr(game, "gate_speed_band", None) == "zero":
            # At rest an old position cannot improve by coasting or braking again.
            # Retry fresh calibrated frames here, then use the recovery map below.
            await asyncio.sleep(.10)
            continue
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
    near_entrance = _near_gate_area(previous) and getattr(game, "gate_map_phase", None) == "driving"
    if near_entrance or (_gate_location_confirmed(game, previous) and distance(previous, GATE) <= GATE_ACCESS_ROAD_DEPTH):
        phase = "recovery" if _can_read_recovery_map(game) else "alignment"
        point, heading = await _gate_map_fix(game, phase=phase)
        travel = _runup_distance(point, heading)
        if travel is not None and "runup" not in getattr(game, "gate_map_reads", {}):
            duration = min(1.85, max(.75, math.sqrt(travel / .012)))
            game.ctx.log(f"门外已确认车头指向门道，直行 {duration:.2f} 秒横移入线，再停稳复核大地图")
            await pulse_throttle(game, duration, 0.)
            await _brake_to_rest(game, "Space")
            point, heading = await _gate_map_fix(game, phase="runup")
        game.gate_pose_relocated = True
        game.gate_pose_source = "recovery_map"
        game.gate_speed_band = "zero"
        return point, heading, True
    reads = getattr(game, "gate_map_reads", {})
    source = "road_relocated"
    if getattr(game, "police_pickup_position", None) is not None or "road" in reads or "entry" in reads or anchored:
        point, heading = await _recover_stopped_road_pose(game, previous)
    else:
        point = None
    if point is None:
        # The car is still on the road. The camp boundary can legitimately be
        # outside the viewport even on the second or third map opening.
        phase = "road"
        game.ctx.log(f"小地图未确认{missing}，停车用放大地图重新定位")
        point, heading = await _gate_map_fix(game, phase=phase)
        if _mapped_inside_entrance(point):
            source = "recovery_map"
    game.gate_frozen_road_sample = None
    game.gate_pose_relocated = True
    game.gate_pose_source = source
    game.gate_speed_band = "zero"
    return point, heading, True


async def _recover_stopped_road_pose(game, previous):
    """Retry the local road match while stationary without spending another map opening."""
    candidate = None
    for _ in range(4):
        pixels = reference(await game.frame(fresh=True))
        yaw = arrow(pixels, MINIMAP_ARROW_CENTER)
        landmark = vehicle_landmark_fix(pixels)
        road = vehicle_minimap_fix(pixels, previous, radius=.14, allow_low_contrast=True)
        cross_checked = landmark is not None and road is not None and distance(landmark, road) <= .020
        point = road if cross_checked else landmark or road
        radius = .17 if cross_checked else .10
        if (yaw is not None and point is not None and stopped_police_meter(pixels)
                and distance(previous, point) <= radius):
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


def _gate_transect_x(before, after, y):
    if not after[1] <= y <= before[1] or before[1] == after[1]:
        return None
    fraction = (before[1] - y) / (before[1] - after[1])
    return before[0] + fraction * (after[0] - before[0])


def _in_doorway(x):
    return x is not None and GATE_PILLAR_CLEAR_X[0] <= x <= GATE_PILLAR_CLEAR_X[1]


def _crossed_south_gate(before, after):
    return after[1] < GATE[1] and _in_doorway(_gate_transect_x(before, after, GATE[1]))


def _cleared_gate_span(before, after):
    front_inside = _straddles_gate(before) and _in_doorway(before[0])
    return ((_crossed_south_gate(before, after) or front_inside)
            and _in_doorway(_gate_transect_x(before, after, GATE[1] - GATE_INSIDE_DEPTH)))


def _map_crossing_span(start, end):
    """Two zoomed maps bracket both gate lines during a steering-free forward run."""
    if not start or not end or not start.get("map_evidence") or not end.get("map_evidence"):
        return None
    before, after = start["position"], end["position"]
    if not (_has_gate_line(before, start["heading"]) and _mapped_inside_entrance(after)
            and _crossed_south_gate(before, after) and _cleared_gate_span(before, after)):
        return None
    course = bearing_deg(before, after) % 360.
    if max(abs(angle_diff_deg(0., yaw)) for yaw in (course, start["heading"], end["heading"])) > 5.:
        return None
    return {"start": start, "end": end, "course": course}


def _mapped_inside_entrance(point):
    """Require enough clearance for the rear of the car to pass the gate."""
    return INNER_FORK[1] - .10 <= point[1] <= GATE[1] - GATE_INSIDE_DEPTH and abs(point[0] - GATE[0]) <= .080


def _can_back_through_gate(point, heading):
    if point[1] < INNER_FORK[1] or abs(angle_diff_deg(heading, 0.)) >= 45.:
        return False
    slope = math.tan(math.radians(heading))
    return all(_in_doorway(point[0] + (point[1] - y) * slope)
               for y in (GATE[1] - GATE_INSIDE_DEPTH, GATE[1] + GATE_PILLAR_DEPTH))


async def _restage_unverified_crossing(game, reason, crossing, point, heading):
    """Measure the parked car, clear both posts backwards, and verify an outside launch."""
    ctl = game.browser.input
    await ctl.key_up("w")
    await _brake_to_rest(game, "Space")
    point, heading = await _gate_map_fix(game, phase="alignment")
    attempts = game.gate_reentry_attempts
    now = time.monotonic()
    record = {"reason": reason, "at": now, "inside": point, "heading": heading, "rejected_crossing": crossing,
              "initial_map": getattr(game, "gate_alignment_map_fix", None), "reverse_fixes": []}
    previous = attempts[-1] if attempts else None
    attempts.append(record)
    if (previous and now - attempts[0]["at"] >= 115. and previous["reason"] == reason
            and distance(previous["inside"], point) <= .005 and abs(angle_diff_deg(previous["heading"], heading)) <= 2.):
        await safe_abort(game, "overworld_v2_gate_reentry_stalled", "持续重过后，两次实测仍停在同一错误位置或朝向",
                         position=point, state=record)
    if point[1] < GATE[1] + GATE_INSIDE_DEPTH:
        if not _can_back_through_gate(point, heading) and point[1] >= INNER_FORK[1] and can_align_parking(point):
            center = sum(GATE_PILLAR_CLEAR_X) / 2.
            target = ParkingTarget((center, ENTRANCE_STOP[1]), 0., .004, 5.)
            _, _, record["inside_adjustments"] = await align_parking(game, tracked_pose=(point, heading),
                                                                     entrance=True, parking_target=target)
            point, heading = await _gate_map_fix(game, phase="alignment")
        stalled = False
        while point[1] < GATE[1] + GATE_INSIDE_DEPTH:
            if not _can_back_through_gate(point, heading):
                await safe_abort(game, "overworld_v2_gate_reentry_clearance", "停稳定位未确认沿车尾方向退过两侧门柱的净空",
                                 position=point, state={**record, "heading": heading})
            before = point
            seen = point
            await ctl.key_down("s")
            try:
                async with asyncio.timeout(GATE_PILLAR_REVERSE_SECONDS if stalled else GATE_REVERSE_SECONDS):
                    while True:
                        seen, yaw, seated = await _read_gate_pose(game, point, motion_only=True)
                        if not seated or seen is None or yaw is None or game.gate_pose_estimated:
                            break
                        point, heading = seen, yaw
                        if point[1] >= GATE[1] + GATE_INSIDE_DEPTH or not _can_back_through_gate(point, heading):
                            break
                        await asyncio.sleep(.12)
            except TimeoutError:
                pass
            finally:
                await ctl.key_up("s")
            await _brake_to_rest(game, "Space")
            point, heading = await _gate_map_fix(game, phase="alignment")
            record["reverse_fixes"].append({"point": point, "heading": heading,
                                           "map": getattr(game, "gate_alignment_map_fix", None)})
            no_progress = point[1] - before[1] < .002
            if stalled and no_progress:
                await safe_abort(game, "overworld_v2_gate_reentry_blocked", "回撤给油后两次停稳大图均未确认车身向门外移动",
                                 position=point, state=record)
            stalled = no_progress
    record["outside"] = point
    record["outside_map"] = getattr(game, "gate_alignment_map_fix", None)
    game.gate_entry_fix = game.gate_last_safe_launch = game.gate_recovery_fix = None
    game.gate_entry_anchored = game.gate_motion_only = _near_gate_area(point)
    game.ctx.log(f"第 {len(attempts)} 次重新进门，停稳大图确认整车在门外 {point}，重新采集过门车头")
    return point, heading


async def _confirm_relocated_gate_crossing(game, point, heading, on_crossing):
    entry = getattr(game, "gate_entry_fix", None)
    launch = getattr(game, "gate_last_safe_launch", None)
    candidates = [launch, (entry["position"], entry["heading"]) if entry else None]
    start = next((pose for pose in candidates if pose and _has_gate_line(*pose) and _cleared_gate_span(pose[0], point)), None)
    if start is None or not _mapped_inside_entrance(point):
        return None
    recovery = getattr(game, "gate_recovery_fix", None) or {}
    crossing = {"from": start[0], "launch_heading": start[1], "to": point, "at": time.monotonic(),
                "position_source": "recovery_map", "fast_entry_verified": False, "fastest_speed_band": None,
                "map_evidence": recovery.get("map_evidence"),
                "evidence": await game.capture_evidence(f"police_crossing_recovered_{time.time_ns()}", fresh=True, required=True)}
    if on_crossing is not None:
        on_crossing(crossing)
    game.ctx.log(f"恢复地图已核对整车进门，车位 {point[0]:.4f},{point[1]:.4f}，继续门内停车")
    return crossing


def _has_gate_line(point, heading):
    """Check whether continuing on the current heading clears the doorway."""
    depth = point[1] - GATE[1]
    slope = math.tan(math.radians(heading))
    return (0. <= depth <= GATE_LINE_DISTANCE
            and abs(angle_diff_deg(0., heading)) <= 5.
            and _in_doorway(point[0] + max(0., depth - GATE_PILLAR_DEPTH) * slope)
            and _in_doorway(point[0] + (depth + GATE_INSIDE_DEPTH) * slope))


def _gate_runup_course(point, heading):
    """Straighten through the last bend, accounting for sideways travel during unwinding."""
    depth = point[1] - GATE[1]
    center = sum(GATE_PILLAR_CLEAR_X) / 2.
    yaw = angle_diff_deg(heading, 0.)
    if not GATE_REVERSE_DEPTH < depth <= .145 or abs(point[0] - center) > .035 or abs(yaw) > 55.:
        return None
    # Use the same low-speed turn radius used by the stopped alignment controller.
    # At 336 degrees the nose keeps moving left while the steering returns it to north.
    settled_x = point[0] + math.copysign(.05 * (1. - math.cos(math.radians(yaw))), yaw)
    lead = max(.030, min(.075, depth - GATE_REVERSE_DEPTH))
    target = center, point[1] - lead
    desired = 0. if abs(center - settled_x) <= .002 else bearing_deg((settled_x, point[1]), target)
    desired = max(-22., min(22., desired))
    return target, angle_diff_deg(desired, heading)


def _in_gate_apron(point):
    return abs(point[0] - GATE[0]) <= .225 and .005 <= point[1] - GATE[1] <= .190


def _axis_move(point, heading, curvature, first_gear=None, contact=None):
    center = sum(GATE_PILLAR_CLEAR_X) / 2.
    target = center, GATE[1] + .066
    # Leave enough pavement in front to straighten, even when starting beside the wall.
    wall_limit = min(point[1], GATE[1] + .026) - .0001

    def clear(p):
        return (wall_limit <= p[1] <= GATE[1] + .190 and abs(p[0] - center) <= .225
                and distance(p, TREE_STOP) > .045 and (contact is None or distance(p, contact) > .014))

    def aligned(p, yaw):
        return abs(p[0] - center) <= .0045 and _has_gate_line(p, yaw)

    return steering_move(point, heading, curvature, target, 0., clear, aligned,
                         steps=(.010, -.010, .024, -.024, .044, -.044), first_gear=first_gear, check_midpoint=True)


def _doorway_heading_error(point, heading):
    if GATE_PILLAR_CLEAR_X[0] <= point[0] <= GATE_PILLAR_CLEAR_X[1]:
        return angle_diff_deg(0., heading)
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
    if _has_gate_line(point, heading):
        return None
    error = _doorway_heading_error(point, heading)
    if abs(error) <= 1.5:
        return None
    return "a" if error > 0 else "d"


def _centered_recovery_line(point, heading):
    return (_has_gate_line(point, heading)
            and GATE_RUNUP_MIN - .005 <= point[1] - GATE[1] <= GATE_APPROACH_COMMIT_DISTANCE)


def _in_gate_recovery_area(point):
    return (-GATE_INSIDE_DEPTH < point[1] - GATE[1] <= GATE_REVERSE_DEPTH
            and abs(point[0] - GATE[0]) <= .13)


def _straddles_gate(point):
    return GATE[1] - GATE_INSIDE_DEPTH < point[1] < GATE[1] and abs(point[0] - GATE[0]) < GATE_HALF_WIDTH


def _can_finish_gate_line(point, heading):
    return (_has_gate_line(point, heading)
            or (_straddles_gate(point) and _in_doorway(point[0]) and abs(angle_diff_deg(0., heading)) <= 5.
                and _in_doorway(point[0] + (point[1] - GATE[1] + GATE_INSIDE_DEPTH) * math.tan(math.radians(heading)))))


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


def _recovery_course(point, heading, target, obstacle, previous_recovery):
    turn = angle_diff_deg(bearing_deg(point, target), heading)
    side = ("a" if turn < 0 else "d") if abs(turn) > 3 else ("a" if point[0] >= target[0] else "d")
    if obstacle[1] - GATE[1] <= GATE_ACCESS_ROAD_DEPTH:
        return side, None
    if previous_recovery:
        gap = distance(previous_recovery["obstacle"], obstacle)
        if (gap < .020 and not previous_recovery["cleared"]) or (gap < .050 and abs(turn) < 15.):
            side = "a" if previous_recovery["side"] == "d" else "d"
    yaw = math.radians(heading)
    offset = -.050 if side == "a" else .050
    detour = (obstacle[0] + .026 * math.sin(yaw) + offset * math.cos(yaw),
              obstacle[1] - .026 * math.cos(yaw) + offset * math.sin(yaw))
    return side, detour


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


def _reverse_clearance(origin, point, heading):
    yaw = math.radians(heading)
    return (origin[0] - point[0]) * math.sin(yaw) + (point[1] - origin[1]) * math.cos(yaw)


async def _back_away(game, obstacle, heading, *, clearance_needed=.030):
    """Back in measured bursts; a short first burst need not clear the full obstacle."""
    ctl = game.browser.input
    held = 0.
    stopped_reverse = None
    clearance = 0.
    checkpoint = 3.
    best_clearance = 0.
    stagnant = 0
    point = obstacle
    await stop_if_driver_in_danger(game, await game.frame(fresh=True), point)
    while clearance < clearance_needed:
        duration = min(.50, checkpoint - held)
        await ctl.hold("s", duration)
        held += duration
        if getattr(game, "gate_entry_anchored", False):
            fix, _, seated = await _read_gate_pose(game, point)
            if not seated or getattr(game, "gate_pose_estimated", False):
                fix = None
        else:
            frame = await game.frame(fresh=True)
            pixels = reference(frame)
            fix = vehicle_landmark_fix(pixels) or vehicle_minimap_fix(pixels, obstacle)
            if fix is None or not stopped_police_meter(pixels):
                stopped_reverse = None
            elif stopped_reverse is None or distance(fix, stopped_reverse[0]) > .006:
                stopped_reverse = fix, held
            stalled = stopped_reverse is not None and held - stopped_reverse[1] >= 1.
            await stop_if_driver_in_danger(game, frame, point,
                                           blocked_reason="持续倒车仍为零速且车位未动" if stalled else None,
                                           repeated_contact=stalled)
        if fix is not None and distance(obstacle, fix) <= .12:
            point = fix
            clearance = _reverse_clearance(obstacle, fix, heading)
        if held < checkpoint and clearance < clearance_needed:
            continue
        await _brake_to_rest(game, "Space")
        point, stopped_heading = await _stopped_gate_pose(
            game, point, motion_only=getattr(game, "gate_entry_anchored", False))
        clearance = _reverse_clearance(obstacle, point, heading)
        if clearance >= clearance_needed:
            break
        stagnant = 0 if clearance >= best_clearance + .002 else stagnant + 1
        best_clearance = max(best_clearance, clearance)
        if clearance < -.004 or stagnant >= 2:
            await safe_abort(game, "overworld_v2_obstacle_clearance", "倒车方向不符或连续停稳复核未取得更多净空",
                             position=point, state={"obstacle": obstacle, "heading": heading,
                                                    "reverse_clearance": clearance}, capture_map=True)
        checkpoint = held + (1. if .012 <= clearance else 2.)
    game.ctx.log(f"倒车给 S {held:.2f} 秒，测得后移 {clearance:.3f} 地图单位，已松刹车")
    return point, stopped_heading


async def _release_gate_steering(ctl, side, done, seconds):
    try:
        async with asyncio.timeout(seconds):
            await done.wait()
    except TimeoutError:
        pass
    finally:
        await ctl.key_up(side)


async def _drive_past_road_obstacle(game, point, obstacle, heading, side, steer_seconds):
    """Keep power on through the detour until the car moves beyond the contact point."""
    ctl = game.browser.input
    game.last_parked_world_map = None
    await ctl.key_down("w")
    try:
        await ctl.hold(side, steer_seconds)
        # Give rolling cars time to clear the obstruction. Reset the progress
        # deadline only for measured forward travel along the original chassis.
        progress = -_reverse_clearance(obstacle, point, heading)
        progress_at = time.monotonic()
        async with asyncio.timeout(5.):
            while time.monotonic() - progress_at < 2.:
                fix, _, seated = await _read_gate_pose(game, point, road_bridge=True)
                if not seated:
                    await ctl.key_up("w")
                    fix, _, seated = await _read_gate_pose(game, point, road_bridge=True, use_drive_help=True)
                    if not seated:
                        await safe_abort(game, "overworld_v2_driver_hud_lost", "绕障时新画面和驾驶按键提示均未确认驾驶位", position=point)
                    await ctl.key_down("w")
                if fix is not None and not getattr(game, "gate_pose_estimated", False):
                    point = fix
                    forward = -_reverse_clearance(obstacle, point, heading)
                    if forward >= .008:
                        game.ctx.log("小地图已确认车身驶过原遇阻位置")
                        break
                    if forward >= progress + .003:
                        progress, progress_at = forward, time.monotonic()
                await asyncio.sleep(.12)
    except TimeoutError:
        pass
    finally:
        await ctl.key_up("w")
    return point


async def _rejoin_gate_axis(game, point, heading, alignment):
    """Re-plan after each measured arc until one straight run clears both posts."""
    ctl = game.browser.input
    center = sum(GATE_PILLAR_CLEAR_X) / 2.
    curvature = 1000.
    gain = {"s": .024, "w": .022}
    first_gear = -1 if point[1] < GATE[1] + .12 and abs(angle_diff_deg(heading, 0.)) <= 55. else None
    contact = None
    best = distance(point, (center, GATE[1] + .066))
    improved = time.monotonic()
    last_map_at = improved
    while _in_gate_apron(point):
        aligned = _has_gate_line(point, heading) and abs(point[0] - center) <= .005
        if aligned or time.monotonic() - last_map_at > 9.:
            point, heading = await _gate_map_fix(game, phase="alignment")
            last_map_at = time.monotonic()
            if _has_gate_line(point, heading) and abs(point[0] - center) <= .005:
                game.ctx.log("放大地图确认车身已回到南门轴线，接直线过门")
                return point, heading
        move = _axis_move(point, heading, curvature, first_gear, contact)
        if move is None:
            break
        step, turn = move
        gear, side = ("w" if step > 0 else "s"), {-1: "a", 0: None, 1: "d"}[turn]
        seconds = max(.35, min(1.85, (abs(step) / gain[gear]) ** .55))
        before, old_heading = point, heading
        game.last_parked_world_map = None
        if side:
            await ctl.key_down(side)
        try:
            await ctl.hold(gear, seconds)
        finally:
            if side:
                await ctl.key_up(side)
        await _brake_to_rest(game, "Space")
        fix, yaw = await _stopped_gate_pose(game, before, allow_missing=True)
        if fix is None or yaw is None or distance(before, fix) < .003:
            fix, yaw = await _gate_map_fix(game, phase="alignment")
            last_map_at = time.monotonic()
        point, heading = fix, yaw
        travel = distance(before, point)
        first_gear = None
        if travel < .003:
            direction = math.copysign(.023, step)
            angle = math.radians(old_heading)
            contact = before[0] + direction * math.sin(angle), before[1] - direction * math.cos(angle)
            first_gear = -1 if step > 0 else 1
        elif travel <= .085:
            gain[gear] = max(.008, min(.060, (gain[gear] + travel / seconds ** 1.82) / 2.))
            if turn:
                measured = angle_diff_deg(heading, old_heading) / (turn * math.copysign(travel, step))
                if 350. <= measured <= 2000.:
                    curvature = (curvature + measured) / 2.
        alignment.append({"from": before, "from_heading": old_heading, "to": point, "to_heading": heading,
                          "gear": gear, "steer": side, "seconds": round(seconds, 2), "axis_error": point[0] - center})
        game.ctx.log(f"回门轴 {gear.upper()}+{(side or '直行').upper()} {seconds:.2f} 秒，"
                     f"实移 {travel:.3f}，横偏 {point[0]-center:+.3f}，车头 {heading:.1f}°")
        score = distance(point, (center, GATE[1] + .066)) + abs(angle_diff_deg(heading, 0.)) * .00065
        if score < best - .003:
            best, improved = score, time.monotonic()
        if time.monotonic() - improved > 40.:
            point, heading = await _gate_map_fix(game, phase="alignment")
            if abs(point[0] - center) >= .02 and contact is not None:
                await stop_if_driver_in_danger(game, await game.frame(fresh=True), point,
                                               blocked_reason="回门轴持续受阻", repeated_contact=True)
            break
    return point, heading


async def _adjust_gate_pose(game, point, heading, alignment, *, lane_shift=0.):
    if not lane_shift and _in_gate_apron(point) and abs(point[0] - GATE[0]) > .045:
        return await _rejoin_gate_axis(game, point, heading, alignment)
    ctl = game.browser.input
    stalled_once = False
    advancing = False
    last_map_pose = None
    best_error = math.inf
    improved_at = time.monotonic()
    aim_x = GATE_DOORWAY_CENTER[0] + lane_shift
    left, right = (aim_x - .002, aim_x + .002) if lane_shift else GATE_PILLAR_CLEAR_X
    while _near_gate_area(point):
        if _has_gate_line(point, heading) and (not lane_shift or left <= point[0] <= right):
            return point, heading
        # Near the wall, first create depth. Further out, steer forward
        # toward a point on the entry lane and unwind as we reach it.
        depth = point[1] - GATE[1]
        lateral = abs(point[0] - aim_x)
        runup = min(.130, GATE_RUNUP_MIN + .75 * max(0., lateral - .015))
        forward = depth >= runup or (advancing and depth >= .018)
        if lateral <= .030 and depth >= .024 and abs(angle_diff_deg(0., heading)) > 55.:
            forward = True
        advancing = forward
        if forward:
            aim = (aim_x, max(GATE[1] + .025, point[1] - max(.030, .65 * lateral)))
            desired = bearing_deg(point, aim)
            yaw = math.radians(angle_diff_deg(heading, 0.))
            # Turning to north also moves the axle sideways. Start unwinding
            # before the car reaches the lane instead of driving across it.
            aligned_x = point[0] + math.copysign(.05 * (1. - math.cos(yaw)), yaw)
            if left + .001 <= aligned_x <= right - .001 or left <= point[0] <= right:
                desired = 0.
        else:
            desired = 0.
            if abs(angle_diff_deg(heading, 0.)) > 90.:
                break
        error = angle_diff_deg(desired, heading)
        side, _ = forward_steering(error if forward else -error)
        key = "w" if forward else "s"
        before = point, heading
        if side:
            await ctl.key_down(side)
        try:
            duration = (.90 if abs(error) > 12. else .65) if forward else (.70 if depth < .030 else .55)
            if not forward and lateral > .045:
                duration = 1.65 if abs(error) > 12. else min(2.1, max(.7, (runup - depth) / .025))
            if forward and stalled_once:
                duration = min(1.10, duration + .30)
            await ctl.hold(key, duration)
        finally:
            if side:
                await ctl.key_up(side)
        await _brake_to_rest(game, "Space")
        fix, yaw = await _stopped_gate_pose(game, point, allow_missing=True)
        missing = fix is None or yaw is None
        if missing:
            fix, yaw = await _gate_map_fix(game, phase="alignment")
        point, heading = fix, yaw
        alignment.append({"from": before[0], "from_heading": before[1], "to": point,
                          "to_heading": heading, "gear": key, "steer": side})
        game.ctx.log(f"门外调位 {key}+{side or '直行'}，车位 {point}，车头 {heading:.1f}°")
        unchanged = distance(before[0], point) < .002 and abs(angle_diff_deg(heading, before[1])) < 2.
        pose_error = abs(point[0] - lane_shift - GATE_DOORWAY_CENTER[0]) + abs(angle_diff_deg(0., heading)) / 1500.
        if pose_error < best_error - .002:
            best_error, improved_at = pose_error, time.monotonic()
        conflict = getattr(game, 'gate_lane_conflict', False) and last_map_pose is None
        if missing or conflict or (unchanged and stalled_once) or time.monotonic() - improved_at > 15.:
            if not missing:
                point, heading = await _gate_map_fix(game, phase="alignment")
            alignment[-1].update(to=point, to_heading=heading, world_map=getattr(game, "gate_alignment_map_fix", None))
            if (last_map_pose and distance(point, last_map_pose[0]) < .002
                    and abs(angle_diff_deg(heading, last_map_pose[1])) < 2.):
                game.ctx.log("停稳大地图复核确认车身仍在原地，转入遇阻恢复")
                break
            last_map_pose = point, heading
            advancing = False
            best_error, improved_at = math.inf, time.monotonic()
        stalled_once = unchanged
    return point, heading


async def _recover_gate_line(game, point, heading, alignment, *, wall_side=None):
    ctl = game.browser.input
    if not _straddles_gate(point) and abs(angle_diff_deg(0., heading)) > 55.:
        point, heading = await _adjust_gate_pose(game, point, heading, alignment)
        if _has_gate_line(point, heading):
            return point, heading
        if not _near_gate_area(point) and point[1] > GATE[1]:
            alignment.append({"to": point, "heading": heading, "rejoin_road": True})
            return point, heading
        if not _in_gate_recovery_area(point) or abs(angle_diff_deg(0., heading)) > 90.:
            await safe_abort(game, "overworld_v2_gate_alignment", "门外调位仍未对线",
                             position=point, state={"heading": heading, "alignment": alignment}, capture_map=True)
    before_image = await game.capture_evidence(f"police_gate_align_before_{time.time_ns()}", fresh=False, required=True)
    first_alignment = len(alignment)
    reverse_start = point
    reverse_heading = heading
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
            # If the nose already points across the road, use the reverse
            # steering sign that brings it back toward north.
            north_error = angle_diff_deg(0., heading)
            if abs(north_error) >= 35.:
                side, _ = forward_steering(-north_error)
            else:
                side = wall_side if attempt == 0 else ("d" if wall_side == "a" else "a")
        else:
            side = None if in_doorway else _doorway_backing_steer(point, heading)
        reverse_limit = min(reverse_budget, GATE_PILLAR_REVERSE_SECONDS if in_doorway or (side and not _has_gate_line(point, heading))
                            else GATE_REVERSE_SECONDS)
        steer_limit = min(2.05, .55 + abs(_doorway_heading_error(point, heading)) / 34.) if side else 0.
        if wall_side:
            steer_limit = min(2.05, reverse_limit)
        elif point[1] - GATE[1] >= GATE_RUNUP_MIN:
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
                    fix, yaw, seated = await _read_gate_pose(game, point, motion_only=True)
                    if not seated:
                        continue
                    if yaw is not None:
                        heading = yaw
                        fresh_heading = True
                    if fix is not None and not getattr(game, "gate_pose_estimated", False):
                        point = fix
                        fresh_position = distance(point, before[0]) >= .002
                    if wall_side:
                        moved_inward = abs(reverse_start[0] - GATE[0]) - abs(point[0] - GATE[0])
                        if attempt == 0 and moved_inward >= .012 and point[1] - reverse_start[1] >= .025:
                            break
                        if attempt == 1 and fresh_position and fresh_heading and abs(_doorway_heading_error(point, heading)) <= 7.:
                            break
                        continue
                    backed = _reverse_clearance(reverse_start, point, reverse_heading)
                    if fresh_position and fresh_heading and _centered_recovery_line(point, heading):
                        break
                    if fresh_position and backed >= .020 and (point[1] - GATE[1] >= reverse_depth
                                                              or backed >= reverse_travel):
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
        fix, yaw = await _stopped_gate_pose(game, point, allow_missing=True)
        if fix is None or yaw is None:
            point, heading = await _gate_map_fix(game, phase="alignment")
            source = "alignment_map"
        else:
            point, heading = fix, yaw
            source = getattr(game, "gate_pose_source", None) or "relative"
        backed = _reverse_clearance(reverse_start, point, reverse_heading)
        alignment.append({"from": before[0], "from_heading": before[1], "to": point, "to_heading": heading,
                          "reverse_held_seconds": held, "steer": side, "position_source": source})
        game.ctx.log(f"门口短倒第 {attempt + 1} 次，S+{side or '直退'} {held:.2f} 秒，"
                     f"已刹停，车位 {point[0]:.3f},{point[1]:.3f}，车头 {heading:.0f}°，依据 {source}")
        if _centered_recovery_line(point, heading):
            break
        if wall_side:
            continue
        if backed >= .020 and (point[1] - GATE[1] >= reverse_depth or backed >= reverse_travel):
            break
    if _reverse_clearance(reverse_start, point, reverse_heading) < .020:
        if source != "alignment_map":
            point, heading = await _gate_map_fix(game, phase="alignment")
            source = "alignment_map"
        # Turning the nose can clear the posts without backing a full car length.
        # Drive 197 had a verified clear ray from .058 outside the gate. Another
        # straight reverse took it .087 downhill and back toward the pursuers.
        clear_runup = _centered_recovery_line(point, heading)
        if not clear_runup and _reverse_clearance(reverse_start, point, reverse_heading) < .020:
            point, heading = await _back_away(game, point, heading, clearance_needed=.020)
            source = "relative"
        alignment[-1]["clearance_fix"] = {"position": point, "heading": heading}
    if point[1] > GATE[1] + GATE_ENTRY_CALIBRATION_DEPTH:
        if source != "alignment_map":
            point, heading = await _gate_map_fix(game, phase="alignment")
        if point[1] > GATE[1] + GATE_ENTRY_CALIBRATION_DEPTH:
            alignment[-1]["rejoin_road"] = point
            game.ctx.log("坡上倒车已退到门前校准区外，重新直达门口")
            return point, heading
    alignment[first_alignment]["before_evidence"] = before_image
    alignment[-1]["after_evidence"] = await game.capture_evidence(
        f"police_gate_align_after_{time.time_ns()}", fresh=True, required=True,
    )
    if wall_side:
        moved_inward = abs(reverse_start[0] - GATE[0]) - abs(point[0] - GATE[0])
        if moved_inward < .006 or point[1] - reverse_start[1] < .014:
            point, heading = await _adjust_gate_pose(game, point, heading, alignment)
            if not _has_gate_line(point, heading):
                await safe_abort(game, "overworld_v2_gate_wall_restage", "门外调位未确认对准门洞",
                                 position=point, state={"heading": heading, "alignment": alignment}, capture_map=True)
    elif not _centered_recovery_line(point, heading):
        if point[1] >= GATE[1]:
            point, heading = await _adjust_gate_pose(game, point, heading, alignment)
        if not _has_gate_line(point, heading):
            await safe_abort(game, "overworld_v2_gate_alignment", "门外调位后仍未确认门洞方向",
                             position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                             capture_map=True)

    return point, heading


async def _stopped_post_correction(game, point, heading):
    if not (0. <= point[1] - GATE[1] <= .075 and abs(angle_diff_deg(0., heading)) <= 5.):
        return None
    readings = []
    braked = False
    for _ in range(8):
        pixels = reference(await game.frame(fresh=True))
        # The zoomed map can still be fading out after the close input returns.
        speed = "map" if map_zoom_controls(pixels) else cruiser_speed_band(pixels)
        if speed == "zero":
            side = gate_post_correction(pixels)
            reading = {"speed": speed, "side": side}
            if readings and readings[-1] == reading:
                return side
        else:
            reading = {"speed": speed}
            if speed in ("1-9", "10-19", "20+") and not braked:
                await _brake_to_rest(game, "Space")
                braked = True
        readings.append(reading)
        await asyncio.sleep(.12)
    return None


def _entrance_pedal(sample, motion, remaining):
    """Choose a short gas pulse, coast, or brake from the distance still available."""
    kmh = sample.kmh
    if kmh is None:
        kmh = {"zero": 0, "1-9": 7, "10-19": 15, "20+": 25}.get(sample.band)
    if sample.point is None or sample.heading is None or (kmh is None and motion.rate is None):
        return "brake"
    rate = max(motion.rate or 0., (kmh or 0.) * .0015)
    # Reserve the next cloud frame plus braking travel even when the minimap
    # momentarily reports zero movement under the player arrow.
    lead = max(motion.braking_lead(), .003 + rate * .45 + rate * rate / .16)
    if remaining <= lead or rate >= .027:
        return "brake"
    if rate >= (.009 if remaining < .045 else .014):
        return "coast"
    return "power"


def _gate_observation_window(sample, rate, remaining, frame_seconds, *, power):
    """Bound both acceleration and free rolling before the next measured frame."""
    kmh = sample.kmh
    if kmh is None:
        kmh = {"zero": 0, "1-9": 7, "10-19": 15, "20+": 25}.get(sample.band, 20 if rate is None else 0)
    speed = max(rate or 0., kmh * .0015)
    durations = (.75, .55, .32, .16) if speed < .005 else (.32, .20, .12)
    for gas in (*durations, 0.) if power else (0.,):
        # The earlier 1.90 s launch reached 15 km/h. Reserve a steeper
        # acceleration, the next frame interval, and full braking travel.
        peak = speed + .016 * gas
        margin = remaining - .003 - (speed + peak) * gas / 2. - peak * peak / .16
        if margin <= 0.:
            continue
        window = min(2.75, margin / max(peak, .0001))
        if not gas or window >= frame_seconds or (gas == durations[-1] and speed < .003 and window >= .40):
            return gas, window
    return 0., 0.


async def _align_and_cross(game, *, initial_pose, blocked=False, on_crossing=None):
    """Use an already clear doorway line and recover only after a failed entry."""
    game.gate_drive_stage = "南门过门"
    ctl = game.browser.input
    point, heading = initial_pose
    if _mapped_inside_entrance(point):
        return point, heading, None, []
    blocked = blocked or (_straddles_gate(point) and not _can_finish_gate_line(point, heading))
    if not blocked and not _can_finish_gate_line(point, heading):
        return point, heading, None, []

    alignment = []
    speed_rank = {"1-9": 1, "10-19": 2, "20+": 3}
    forward_motion = LongitudinalMotion(getattr(game, "gate_brake_decelerations", None))
    front_pass = None
    outside_map = None
    pending_post = None
    best_distance = distance(point, ENTRANCE_STOP) + abs(angle_diff_deg(heading, 0.)) * .0005
    stagnant_attempts = 0
    while True:
        if blocked:
            front_pass = None
            outside_map = None
            point, heading = await _recover_gate_line(game, point, heading, alignment)
            if alignment and alignment[-1].get("rejoin_road"):
                return point, heading, None, alignment
        if (getattr(game, "gate_crossing_only", False) and _has_gate_line(point, heading)
                and "doorway" not in game.gate_map_reads):
            await _brake_to_rest(game, "Space")
            point, heading = await _gate_map_fix(game, phase="doorway")
            if not _can_finish_gate_line(point, heading):
                if point[1] < GATE[1] or not _near_gate_area(point):
                    await safe_abort(game, "overworld_v2_gate_line_fix", "直行前地图未确认门外起点",
                                     position=point, state={"heading": heading})
                point, heading = await _adjust_gate_pose(game, point, heading, alignment)
                if not _has_gate_line(point, heading):
                    blocked = True
                    continue
        if getattr(game, "gate_crossing_only", False) or pending_post:
            side = pending_post or await _stopped_post_correction(game, point, heading)
            pending_post = None
            previous_post_fix = None
            stagnant_post = 0
            while side:
                outside_map = None
                point, heading = await _gate_map_fix(game, phase="alignment")
                if previous_post_fix is not None:
                    stagnant_post = stagnant_post + 1 if side * (point[0] - previous_post_fix[0]) < .002 else 0
                if stagnant_post >= 3:
                    await safe_abort(game, "overworld_v2_gate_pillar_clearance", "连续调位后大地图仍未确认车身远离门柱",
                                     position=point, state={"heading": heading, "alignment": alignment}, capture_map=True)
                previous_post_fix = point
                left, right = GATE_PILLAR_CLEAR_X
                center = (left + right) / 2.
                toward_clear_lane = side * max(side * center, side * point[0] + .004)
                aim_x = max(left + .002, min(right - .002, toward_clear_lane))
                if side * (aim_x - point[0]) < .003:
                    point, heading = await _recover_gate_line(game, point, heading, alignment,
                                                              wall_side="d" if side > 0 else "a")
                    if alignment and alignment[-1].get("rejoin_road"):
                        return point, heading, None, alignment
                    side = await _stopped_post_correction(game, point, heading)
                    continue
                lane_shift = aim_x - GATE_DOORWAY_CENTER[0]
                game.ctx.log("门外两帧确认前方围栏净空不足，停稳复核大地图后向"
                             + ("右" if side > 0 else "左") + "侧土路调位")
                point, heading = await _adjust_gate_pose(game, point, heading, alignment, lane_shift=lane_shift)
                if not _has_gate_line(point, heading):
                    continue
                side = await _stopped_post_correction(game, point, heading)
        if not _can_finish_gate_line(point, heading):
            if point[1] >= GATE[1] and not _in_gate_recovery_area(point):
                return point, heading, None, alignment
            blocked = True
            continue
        launch, launch_heading = point, heading
        for name in ("gate_alignment_map_fix", "gate_recovery_fix", "gate_entry_fix"):
            mapped = getattr(game, name, None)
            if mapped and mapped["position"] == launch and _has_gate_line(launch, launch_heading):
                outside_map = mapped
                break
        if _has_gate_line(launch, launch_heading):
            game.gate_last_safe_launch = launch, launch_heading
        whole_car_heading = clearance_position = gate_line_x = rear_line_x = None
        clearance_frame = None
        crossing_speed = crossing_kmh = fastest = speed_frame = crossing_speed_frame = None
        missed_line = zero_samples = 0
        line_crossed = _straddles_gate(launch) and _can_finish_gate_line(launch, launch_heading)
        if line_crossed and front_pass is not None:
            _, _, gate_line_x, crossing_speed, crossing_kmh, crossing_speed_frame = front_pass
        else:
            front_pass = None
        missed_transect = False
        stopped_by = "低速进门观察超时"
        stalled_origin = point
        travel_anchor, travel_heading = point, heading
        last_speed = "unknown"
        started = time.monotonic()
        initial_speed = getattr(game, "gate_speed_band", "unknown")
        initial_kmh = 0 if initial_speed == "zero" else getattr(getattr(game, "gate_speed_sample", None), "kmh", None)
        initial_sample = SpeedSample(started, point, heading, initial_speed, initial_kmh)
        forward_motion.observe(initial_sample)
        game.ctx.log(f"车头延长线可通过南门，车头 {heading:.1f}°，距门线 {point[1] - GATE[1]:.3f}，短给油低速入门")
        game.last_parked_world_map = None
        power_seconds = 0.
        power_since_progress = 0.
        no_progress_reads = 0
        needs_post_check = False
        post_seen = False
        last_progress_at = started
        expected_frame = 2.2
        speed_distance = 0.
        last_speed_at = started

        def observe_position(fix, yaw, frame, speed, kmh):
            nonlocal point, line_crossed, whole_car_heading, clearance_frame, clearance_position
            nonlocal missed_transect, gate_line_x, rear_line_x, front_pass
            nonlocal crossing_speed, crossing_kmh, crossing_speed_frame
            if not line_crossed and fix[1] < GATE[1]:
                gate_x = _gate_transect_x(point, fix, GATE[1])
                if gate_x is not None:
                    gate_line_x = gate_x
                    line_crossed = _in_doorway(gate_x)
                    missed_transect |= not line_crossed
                    if line_crossed:
                        crossing_speed, crossing_kmh, crossing_speed_frame = speed, kmh, frame
                        front_pass = launch, launch_heading, gate_x, speed, kmh, frame
            if line_crossed and clearance_frame is None:
                rear_x = _gate_transect_x(point, fix, GATE[1] - GATE_INSIDE_DEPTH)
                if rear_x is not None:
                    rear_line_x = rear_x
                    missed_transect |= not _in_doorway(rear_x)
                    if not missed_transect and _mapped_inside_entrance(fix):
                        whole_car_heading, clearance_frame, clearance_position = yaw, frame, fix
            point = fix

        try:
            # Release W before fetching a cloud frame. Capture latency must
            # never extend an accelerator pulse. A moving approach coasts into
            # the first observation instead of adding power to an unknown speed.
            pulse, frame_budget = _gate_observation_window(initial_sample, None, point[1] - ENTRANCE_STOP[1],
                                                          expected_frame, power=initial_speed == "zero")
            if pulse:
                if getattr(game, "police_first_gas_at", None) is None:
                    game.police_first_gas_at = started
                await ctl.hold("w", pulse)
                power_seconds = power_since_progress = pulse
            async with asyncio.timeout(18.):
                while frame_budget > 0.:
                    reading_at = time.monotonic()
                    async with asyncio.timeout(frame_budget):
                        live_frame = await game.frame(fresh=True)
                        fix, yaw, seated = await _read_gate_pose(
                            game, point, use_drive_help=False, motion_only=True, frame=live_frame, check_road=True,
                        )
                    expected_frame = max(.45, time.monotonic() - reading_at)
                    if not seated:
                        stopped_by = "低速进门仪表失读，停车复核"
                        break
                    speed = getattr(game, "gate_speed_band", "unknown")
                    last_speed = speed
                    observation = getattr(game, "gate_speed_sample", None)
                    tracked_fix = fix if not getattr(game, "gate_pose_estimated", False) else None
                    if observation is None or observation.point != tracked_fix:
                        observation = SpeedSample(time.monotonic(), tracked_fix, yaw, speed)
                    forward_motion.observe(observation)
                    if speed_rank.get(speed, 0) > speed_rank.get(fastest, 0):
                        fastest, speed_frame = speed, live_frame
                    out_of_line = False
                    if tracked_fix is not None:
                        observe_position(tracked_fix, yaw, live_frame, speed, observation.kmh)
                        if clearance_frame is not None:
                            stopped_by = "小地图确认整车过门"
                            break
                        if missed_transect:
                            stopped_by = "过门轨迹超出门柱净空，刹停复核"
                            break
                        intercept = _gate_intercept(point, yaw if yaw is not None else heading)
                        out_of_line = missed_transect or (intercept is not None and not _in_doorway(GATE[0] + intercept))
                    off_axis = out_of_line or (yaw is not None and abs(angle_diff_deg(heading, yaw)) > 16.)
                    missed_line = missed_line + 1 if off_axis else 0
                    if missed_line >= 2 and speed != "zero":
                        stopped_by = "新画面连续显示偏出门洞"
                        break
                    if not off_axis and tracked_fix is not None and tracked_fix[1] <= travel_anchor[1] - .0015:
                        travel_anchor = tracked_fix
                        travel_heading = yaw if yaw is not None else travel_heading
                        no_progress_reads = 0
                        power_since_progress = 0.
                        last_progress_at = time.monotonic()
                    elif tracked_fix is not None:
                        no_progress_reads += 1
                    if speed == "zero" and distance(point, stalled_origin) <= .006:
                        zero_samples += 1
                    else:
                        stalled_origin = point
                        zero_samples = 0
                    if zero_samples >= 3 and power_since_progress >= 1.45:
                        needs_post_check = True
                        stopped_by = "持续给油但车辆无位移"
                        break
                    rolling_without_fix = ((observation.kmh or 0) >= 4
                                           and time.monotonic() - last_progress_at >= 2.5)
                    if no_progress_reads >= 3 and (power_since_progress >= 1.45 or rolling_without_fix or speed in ("10-19", "20+")):
                        needs_post_check = True
                        stopped_by = "未确认继续向前推进，收油制动"
                        break
                    now = time.monotonic()
                    if observation.kmh is not None:
                        speed_distance += observation.kmh * .0015 * (now - last_speed_at)
                    last_speed_at = now
                    # Treat dashboard travel as a braking bound only. Arrival
                    # and crossing angle still need a measured map position.
                    remaining = min(point[1], launch[1] - speed_distance) - ENTRANCE_STOP[1]
                    action = _entrance_pedal(observation, forward_motion, remaining)
                    if action == "brake":
                        stopped_by = "低速进门按制动距离或读数缺失刹停"
                        break
                    straight = tracked_fix is not None and yaw is not None and _can_finish_gate_line(tracked_fix, yaw)
                    duration, frame_budget = _gate_observation_window(observation, forward_motion.rate, remaining,
                                                                     expected_frame, power=action == "power" and straight)
                    if duration:
                        if (no_progress_reads and power_since_progress > 0. and getattr(live_frame, "pixels", None) is not None
                                and gate_post_correction(reference(live_frame))):
                            needs_post_check = True
                            post_seen = True
                            stopped_by = "补油前发现门柱遮挡，停稳复核"
                            break
                        if getattr(game, "police_first_gas_at", None) is None:
                            game.police_first_gas_at = time.monotonic()
                        await ctl.hold("w", duration)
                        power_seconds += duration
                        power_since_progress += duration
        except TimeoutError:
            stopped_by = "观察窗口已用完，立即制动复核车位"
        finally:
            await ctl.key_up("w")
        crossed_at = time.monotonic()
        end_observation = forward_motion.sample
        end_kmh = end_observation.kmh if end_observation is not None else None
        end_position = end_observation.point if end_observation is not None else None
        forward_motion.record("pulse_and_coast", started, crossed_at, launch, end_position,
                              start_speed=initial_kmh, end_speed=end_kmh)
        forward_motion.segments[-1].update(throttle_seconds=round(power_seconds, 3), no_progress_reads=no_progress_reads,
                                           stop_reason=stopped_by)
        brake_at = crossed_at
        if clearance_frame is None:
            # Coast/braking can carry the rear over the gate. Read each braking
            # frame against the same map anchor, before another steering input.
            async def observe_clearance(frame):
                fix, yaw, seated = await _read_gate_pose(game, point, motion_only=True, check_road=True, frame=frame)
                if seated and fix is not None and not getattr(game, "gate_pose_estimated", False):
                    sample = getattr(game, "gate_speed_sample", None)
                    observe_position(fix, yaw, frame, getattr(game, "gate_speed_band", "unknown"),
                                     sample.kmh if sample is not None else None)
            await _brake_to_rest(game, "Space", observe_frame=observe_clearance)
        else:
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
        if (fix is not None and _mapped_inside_entrance(point) and not missed_transect
                and (clearance_frame is not None or _cleared_gate_span(launch, point))):
            if whole_car_heading is not None or outside_map is None:
                break
        stalled = zero_samples >= 3 and power_since_progress >= 1.45 and distance(stalled_origin, point) <= .010
        needs_map = fix is None or line_crossed or (not stalled and last_speed in speed_rank)
        crossing_check = (getattr(game, "gate_crossing_only", False)
                          and getattr(game, "gate_map_phase", None) == "driving")
        if crossing_check or (needs_map and _can_read_recovery_map(game)):
            phase = "recovery" if _can_read_recovery_map(game) else "alignment"
            point, heading = await _gate_map_fix(game, phase=phase)
            fix = point
            position_source = phase + "_map"
            if (_mapped_inside_entrance(point) and not missed_transect
                    and (clearance_frame is not None or _cleared_gate_span(launch, point)
                         or (outside_map and _cleared_gate_span(outside_map["position"], point)))):
                break
            # The newly opened map can correct a lateral bias larger than the
            # stall threshold. Compare zero-speed samples in their own frame.
            stalled = zero_samples >= 3 and power_since_progress >= 1.45
            if (point[1] >= GATE[1] and not _can_finish_gate_line(point, heading)
                    and (not _in_gate_recovery_area(point) or not stalled)):
                return point, heading, None, alignment
        clear = fix is not None and _can_finish_gate_line(point, heading)
        if fix is not None:
            error = distance(point, ENTRANCE_STOP) + abs(angle_diff_deg(heading, 0.)) * .0005
            if error <= best_distance - .0015:
                best_distance, stagnant_attempts = error, 0
            else:
                stagnant_attempts += 1
        if (fix is None or stagnant_attempts >= 3
                or (not clear and not _in_gate_recovery_area(point)) or missed_transect):
            await safe_abort(game, "overworld_v2_gate_crossing_unconfirmed", "直行后未确认整车通过南门",
                             position=point, state={"heading": heading, "speed": fastest, "alignment": alignment,
                                                    "throttle_seconds": round(power_seconds, 3), "no_progress_reads": no_progress_reads,
                                                    "stopped_by": stopped_by, "motion": forward_motion.report()},
                             capture_map=True)
        if needs_post_check and clear:
            pending_post = await _stopped_post_correction(game, point, heading)
        blocked = not clear or (stalled and not pending_post and not post_seen)
        if blocked:
            game.ctx.log("确认持续给油无位移，回撤后重新对准门洞")
        else:
            game.ctx.log("停稳后地图确认车辆已有进展且门洞方向通畅，沿现有方向继续过门")

    seat_at = getattr(game, "police_seated_at", None)
    span = None
    if whole_car_heading is None and position_source.endswith("_map") and not missed_transect:
        end_map = (getattr(game, "gate_recovery_fix", None) if position_source == "recovery_map"
                   else getattr(game, "gate_alignment_map_fix", None))
        if end_map and end_map["position"] == point:
            span = _map_crossing_span(outside_map, end_map)
    crossing = {"whole_car_heading": whole_car_heading, "clearance_position": clearance_position,
                "map_span": span,
                "gate_line_x": gate_line_x, "rear_line_x": rear_line_x,
                "from": front_pass[0] if front_pass else launch,
                "launch_heading": front_pass[1] if front_pass else launch_heading,
                "to": point, "at": crossed_at, "speed_band": crossing_speed,
                "speed_kmh": crossing_kmh, "position_source": position_source, "fastest_speed_band": fastest,
                "fast_entry_verified": crossing_speed == "20+",
                "throttle_seconds": round(power_seconds, 3), "throttle_stop": stopped_by,
                "motion": forward_motion.report(),
                "seat_to_gate_seconds": round(crossed_at - seat_at, 3) if seat_at else None,
                "evidence": await game.capture_evidence(f"police_crossing_{time.time_ns()}", fresh=True, required=True)}
    if clearance_frame is not None:
        crossing["clearance_evidence"] = await game.capture_evidence(
            f"police_gate_clearance_{time.time_ns()}", frame=clearance_frame, required=True)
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
    game.ctx.log(f"已确认整车通过南门，进门最高读取速度档 {fastest or '未读到'}")
    return point, heading, crossing, alignment


async def _parking_hud_after_map(game):
    """Wait for the driving HUD to reappear and check that the released car stays still."""
    zeros = 0
    for _ in range(6):
        scene = await game.frame(fresh=True)
        band = cruiser_speed_band(reference(scene))
        if band in {"1-9", "10-19", "20+"}:
            return scene, "moving"
        zeros = zeros + 1 if band == "zero" else 0
        if zeros == 2:
            return scene, "zero"
        # Cover the map fade without slowing the second zero-speed reading.
        await asyncio.sleep(.24 if band == "unknown" else .12)
    return scene, "unknown"


@limit_gate_map_reads
async def drive_to_camp_gate(
    game, *, just_boarded=False, reposition_gate=False, crossing_only=False, parked_entry=None,
    on_crossing: Callable[[dict], None] | None = None,
):
    """Drive directly toward the south gate and verify the parked position."""
    game.gate_crossing_only = crossing_only
    game.gate_large_impacts = []
    reentry_reason = None
    crossing_callback = None if crossing_only else on_crossing
    ctl = game.browser.input
    fixes = game.gate_approach_fixes
    stationary_throttle = 0.
    stationary_origin = None
    stationary_samples = 0
    first_stall_seen = False
    last_moving_at = None
    previous_recovery = None
    detour_target = None
    detour_heading = None
    alignment = []
    game.gate_entry_anchored = False
    game.gate_map_anchored = False
    game.gate_straight_centerline = ()
    game.gate_motion_only = False
    game.gate_doorway_hint = None
    game.gate_unconfirmed_landmark = None
    game.gate_road_motion = None
    game.gate_frozen_road_sample = None
    game.gate_speed_sample = None
    game.gate_brake_decelerations = []
    road_motion = LongitudinalMotion(game.gate_brake_decelerations)
    game.gate_pose_relocated = False
    game.gate_last_safe_launch = None
    game.gate_recovery_fix = None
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
    game.gate_pose_estimated = False
    if parked_entry is not None:
        # The immediately preceding approach finished at zero speed on this world map.
        pose = parked_entry["gate"], parked_entry["heading"]
        await _anchor_gate_pose(game, *pose)
        game.gate_entry_anchored = game.gate_map_anchored = game.gate_motion_only = True
        game.gate_entry_fix = {"position": pose[0], "heading": pose[1], "map_evidence": parked_entry["map_evidence"]}
        reposition_gate = True
    elif reposition_gate:
        await _brake_to_rest(game, "Space")
        marker = south_gate_landmark_position(initial)
        phase = "entry" if marker is not None and _near_gate_area(marker) else "road"
        pose = await _gate_map_fix(game, phase=phase)
    elif anchor is None:
        pose = _roadside_pose(initial)
    else:
        (origin, heading), parked_mini, game.gate_heading_bias = anchor
        mini = vehicle_minimap_gray(initial)
        step = _checkpoint_motion(parked_mini, mini)
        driver_yaw = math.radians(heading)
        if (step is not None
                and step[0] * math.sin(driver_yaw) - step[1] * math.cos(driver_yaw) < -.004):
            step = None
        if step is not None:
            point = tuple(float(a+b) for a,b in zip(origin,step))
        else:
            fix = _roadside_pose(initial)
            point = fix[0] if fix is not None and distance(origin, fix[0]) <= .085 else None
        game.gate_pose_estimated = point is None
        game.gate_previous_mini = parked_mini if point is None else mini
        if point is None:
            point = origin
        yaw = arrow(initial, MINIMAP_ARROW_CENTER)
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
    game.gate_speed_band = "zero" if reposition_gate else cruiser_speed_band(initial)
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
        if game.gate_entry_anchored and (clear_line or straddling):
            point, heading, crossing, alignment = await _align_and_cross(
                game, initial_pose=(point, heading), blocked=straddling and not _can_finish_gate_line(point, heading),
                on_crossing=crossing_callback,
            )
            passed_gate = crossing is not None or _mapped_inside_entrance(point)
            alignment_seconds = round(time.monotonic() - alignment_start, 2)
    powered = False
    fast_turn_samples = 0
    last_doorway_check = None
    route_checks = [1.426, 1.315] if just_boarded and point[1] > 1.50 else []
    best_gate_distance = distance(point, GATE)
    last_progress = time.monotonic()
    last_stalled_map_distance = None
    try:
        while True:
            if reentry_reason or (passed_gate and crossing_only and crossing is None):
                point, heading = await _restage_unverified_crossing(
                    game, reentry_reason or "门内定位缺少本次过门观测", crossing, point, heading)
                reentry_reason = crossing = None
                powered = passed_gate = False
                game.gate_pose_estimated = False
                stationary_samples, stationary_throttle, stationary_origin = 0, 0., None
                previous_recovery = detour_target = None
                continue
            if crossing_only and crossing is not None:
                await ctl.key_up("w")
                powered = False
                await _brake_to_rest(game, "Space")
                scene = await game.frame(fresh=True)
                if not stopped_police_meter(reference(scene)):
                    scene_path = await game.capture_evidence(f"police_gate_stop_{time.time_ns()}", frame=scene, required=True)
                    await safe_abort(game, "overworld_v2_gate_stop_unconfirmed", "过门后未确认仪表零速",
                                     position=point, state={"crossing": crossing, "stop_evidence": scene_path})
                game.gate_map_phase = "alignment"
                try:
                    point, heading = await vehicle_map_fix(game)
                finally:
                    game.gate_map_phase = "driving"
                observed = crossing.get("whole_car_heading")
                if observed is None and crossing.get("map_span"):
                    observed = crossing["map_span"]["course"]
                if not _mapped_inside_entrance(point):
                    reentry_reason = "停稳大图确认整车仍在门外"
                    scene_path = await game.capture_evidence(f"police_gate_stop_{time.time_ns()}", frame=scene, required=True)
                    crossing = {**crossing, "stop_evidence": scene_path}
                    continue
                point, heading, moves = await align_parking(game, tracked_pose=(point, heading), entrance=True)
                scene, speed = await _parking_hud_after_map(game)
                if speed == "moving":
                    game.ctx.log("关闭停车地图后仪表仍有速度，重新刹稳并实测车位")
                    continue
                scene_path = await game.capture_evidence(f"police_gate_stop_{time.time_ns()}", frame=scene, required=True)
                if speed != "zero":
                    await safe_abort(game, "overworld_v2_gate_stop_unconfirmed", "关闭停车地图后未读到稳定零速",
                                     position=point, state={"crossing": crossing, "stop_evidence": scene_path})
                map_path = await game.capture_evidence(f"police_gate_stop_map_{time.time_ns()}",
                                                       frame=game.last_parked_world_map[2], required=True)
                stopped = {"gate": point, "heading": heading, "target": ENTRANCE_STOP,
                           "position_tolerance": ENTRANCE_STOP_RADIUS, "position_error": distance(point, ENTRANCE_STOP),
                           "crossing": crossing, "stopped": True, "stopped_at": time.monotonic(),
                           "evidence": scene_path, "map_evidence": map_path, "parking_moves": moves, "fixes": fixes}
                course_label = "角度缺帧" if observed is None else f"{observed:.1f}°"
                game.ctx.log(f"南门内定点停稳，过门 {course_label}，停车 {heading:.1f}°，位置偏差 {stopped['position_error']:.4f}")
                if on_crossing is not None:
                    on_crossing(crossing)
                return stopped
            remaining = distance(point, GATE)
            if not game.gate_pose_estimated and remaining <= best_gate_distance - .010:
                best_gate_distance = remaining
                last_progress = time.monotonic()
            if not passed_gate and time.monotonic() - last_progress >= 115.:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                point, heading = await _gate_map_fix(game, phase="alignment")
                if _mapped_inside_entrance(point):
                    crossing = await _confirm_relocated_gate_crossing(game, point, heading, crossing_callback)
                    if crossing is None:
                        reentry_reason = "恢复地图缺少本次过门起点"
                    passed_gate = True
                    alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    continue
                remaining = distance(point, GATE)
                if last_stalled_map_distance is not None and remaining >= last_stalled_map_distance - .010:
                    break
                game.ctx.log("长时间没有接近南门，按停稳的大地图重新接路")
                best_gate_distance = last_stalled_map_distance = remaining
                last_progress = time.monotonic()
                game.gate_pose_estimated = False
                previous_recovery = detour_target = None
                stationary_samples, stationary_throttle, stationary_origin = 0, 0., None
            game.gate_drive_stage = "门内停车" if passed_gate else "直达门口"
            estimated = game.gate_pose_estimated
            game.gate_pose_estimated = False
            if passed_gate:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if estimated or not (crossing and crossing.get("position_source") in ("minimap", "recovery_map", "alignment_map")
                                     and crossing.get("to") == point):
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
                        "reverse_approach": None,
                        "gate_recovery_fix": game.gate_recovery_fix}
            ahead = point[1] - GATE[1]
            doorway_confirmed = _gate_location_confirmed(game, point)
            calibrated_now = False
            if (not game.gate_entry_anchored and (doorway_confirmed or not estimated)
                    and "entry" not in getattr(game, "gate_map_reads", {})
                    and _near_gate_area(point) and ahead <= GATE_ENTRY_CALIBRATION_DEPTH):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                point, heading = await _gate_map_fix(game)
                if _mapped_inside_entrance(point):
                    reentry_reason = "门前校准发现车辆提前进入营地"
                    continue
                if not game.gate_entry_anchored:
                    continue
                calibrated_now, estimated, doorway_confirmed = True, False, True
                ahead = point[1] - GATE[1]
            if (crossing_only and not estimated and _in_gate_apron(point) and ahead <= .155
                    and abs(point[0] - GATE[0]) > (.035 if calibrated_now else .060)):
                if not calibrated_now:
                    if powered:
                        await ctl.key_up("w")
                        powered = False
                    await _brake_to_rest(game, "Space")
                    point, heading = await _gate_map_fix(game, phase="alignment")
                if _in_gate_apron(point) and abs(point[0] - GATE[0]) > .035:
                    point, heading = await _rejoin_gate_axis(game, point, heading, alignment)
                if _has_gate_line(point, heading):
                    game.gate_entry_anchored = game.gate_motion_only = True
                ahead = point[1] - GATE[1]
                doorway_confirmed = _gate_location_confirmed(game, point)
            wall_side = _wall_restage_side(point, heading) if game.gate_entry_anchored else None
            if wall_side is not None:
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
                point, heading = await _recover_gate_line(game, point, heading, alignment, wall_side=wall_side)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                continue
            opens_into_gate = doorway_confirmed and not estimated and _has_gate_line(point, heading)
            near_gate_with_stale_pose = estimated and distance(point, GATE) <= .11
            lost_near_gate = (doorway_confirmed and not game.gate_entry_anchored and near_gate_with_stale_pose
                              and distance(point, GATE) <= .085
                              and (last_doorway_check is None or time.monotonic() - last_doorway_check >= 3.))
            straddling = doorway_confirmed and not estimated and _straddles_gate(point)
            must_restage = (game.gate_entry_anchored and not estimated and not opens_into_gate
                            and not straddling and _in_gate_recovery_area(point))
            if (opens_into_gate or lost_near_gate or straddling or must_restage):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                if not game.gate_entry_anchored:
                    await _brake_to_rest(game, "Space")
                    point, heading = await _gate_map_fix(game)
                    if _mapped_inside_entrance(point):
                        reentry_reason = "首次定位发现车辆提前进入营地"
                        continue
                    if not _near_gate_area(point):
                        game.ctx.log("大地图确认仍在门外，按当前位置直达门前")
                        continue
                elif not opens_into_gate and not calibrated_now:
                    await _brake_to_rest(game, "Space")
                    point, heading = await _stopped_gate_pose(game, point)
                point, heading, crossing, corrections = await _align_and_cross(
                    game, initial_pose=(point, heading), blocked=must_restage, on_crossing=crossing_callback,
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
            if route_checks and point[1] <= route_checks[0]:
                parked_map = getattr(game, "last_parked_world_map", None)
                if (parked_map is not None and parked_map[1] == point
                        and 0. <= time.monotonic() - parked_map[0] < 6.):
                    route_checks.pop(0)
                    continue
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                point, heading = await _gate_map_fix(game, phase="alignment")
                if point[1] <= route_checks[0] + .025:
                    route_checks.pop(0)
                else:
                    # The minimap projected us ahead of the checkpoint. The actual
                    # world map now anchors the next section of the approach.
                    game.ctx.log("小地图提前到达转弯点，按实测车位继续")
                detour_target = None
                continue
            gate_course = (_gate_runup_course(point, heading) if game.gate_entry_anchored and detour_target is None
                           else None)
            intercept = _gate_intercept(point, heading)
            target = approach_target(point) if point[1] > 1.075 else direct_gate_target(point)
            if detour_target is not None:
                past_obstacle = _reverse_clearance(previous_recovery["obstacle"], point, detour_heading) <= -.055
                if ahead <= .12 or past_obstacle or distance(point, detour_target) < .020:
                    detour_target = None
                else:
                    target = detour_target
                    game.gate_drive_stage = "绕过眼前障碍"
            if gate_course is not None:
                target, delta = gate_course
                game.gate_drive_stage = "门前行进中对正"
            else:
                delta = angle_diff_deg(bearing_deg(point, target), heading)
            old_heading = heading
            speed = game.gate_speed_band
            side, steer_time = forward_steering(delta)
            if gate_course is not None and not estimated:
                # A 0.2 s steering tap changed the real heading by only 1–2°
                # on this bend. Hold through the rolling turn, then read yaw again.
                steer_time = max(steer_time, min(.72, abs(delta) / 42.))
            if (not estimated and .055 <= ahead <= .17
                    and point[0] > .534 and delta < -8.):
                steer_time = max(steer_time, .32)
            if estimated:
                if distance(point, GATE) < .11 or getattr(game, "gate_pose_source", None) == "gate_lane":
                    # A visible curve still measures lateral error when longitudinal travel is estimated.
                    steer_time = min(steer_time, .12)
                else:
                    steer_time = min(steer_time, .25)
            started = time.monotonic()
            observed_start_rate = road_motion.rate
            fast_turn_samples = fast_turn_samples + 1 if speed == "20+" and abs(delta) >= 40. else 0
            current_speed = road_motion.sample
            if current_speed is None or current_speed.band != speed:
                current_speed = SpeedSample(started, point, heading, speed)
            current_speed = road_motion.control_sample(current_speed)
            action = road_action(current_speed, road_motion.rate, delta, powered=powered,
                                 cautious=near_gate_with_stale_pose or abs(delta) >= 40.,
                                 fast_turn=fast_turn_samples >= 2, open_road=not estimated and ahead > .115)
            if game.gate_entry_anchored and 0. < ahead <= GATE_ENTRY_CALIBRATION_DEPTH:
                # Brake in the final run-up. Farther out the tree is behind us
                # and a 13 km/h approach still has room to finish the bend.
                if ahead <= GATE_RUNUP_MIN and (estimated or speed in ("10-19", "20+")):
                    action = "brake"
                elif ahead <= .075 and (speed == "20+" or estimated and speed != "zero"):
                    action = "brake"
            want_power = action == "power"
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
            if side:
                await ctl.hold(side, steer_time)
            else:
                await asyncio.sleep(.16)
            # At a hairpin the wheels are now straight. Release the accelerator
            # before waiting for a cloud/OCR frame, so latency cannot extend the
            # throttle pulse along the old heading while looking for the new pose.
            if powered and abs(delta) >= 55. and speed not in ("zero", "1-9"):
                await ctl.key_up("w")
                powered = False
            previous = point
            point, heading, seated = await _gate_road_pose(game, previous)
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
                detour_target = None
                source = getattr(game, "gate_pose_source", "road_relocated")
                fixes.append({"point": point, "heading": heading, "position_source": source, "yaw_change": 0.})
                if source == "recovery_map":
                    if _mapped_inside_entrance(point):
                        crossing = await _confirm_relocated_gate_crossing(game, point, heading, crossing_callback)
                        if crossing is None:
                            reentry_reason = "恢复地图缺少本次过门起点"
                        passed_gate = True
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    else:
                        passed_gate = False
                        crossing = None
                continue
            if (not game.gate_pose_estimated and _mapped_inside_entrance(point)
                    and _gate_location_confirmed(game, point)):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                if game.gate_entry_anchored and _can_read_recovery_map(game):
                    point, heading = await _gate_map_fix(game, phase="recovery")
                    if _mapped_inside_entrance(point):
                        crossing = await _confirm_relocated_gate_crossing(game, point, heading, crossing_callback)
                        if crossing is None:
                            reentry_reason = "恢复地图缺少本次过门起点"
                        passed_gate = True
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    continue
                if game.gate_entry_anchored:
                    point, heading = await _stopped_gate_pose(game, point)
                else:
                    point, heading = await _gate_map_fix(game)
                if _mapped_inside_entrance(point):
                    reentry_reason = "尚未摆正便驶过南门"
                    continue
                continue
            yaw_change = angle_diff_deg(heading, old_heading)
            fixes.append({"from": previous, "point": point, "heading": heading, "turn": round(delta,1), "target": target,
                          "projected_gate_offset": intercept, "steer": side, "yaw_change": round(yaw_change,1),
                          "control": action, "speed_kmh": current_speed.kmh})
            phase = game.gate_drive_stage
            drive_action = {"brake": "轻刹", "power": "给油", "coast": "收油"}[action]
            speed_text = ("漏读，沿用近期 " + current_speed.band
                          if speed == "unknown" and current_speed.band != "unknown"
                          else "漏读，按小地图位移控速" if speed == "unknown" and road_motion.rate is not None else speed)
            game.ctx.log(f"{phase}，仪表 {speed_text}，{drive_action}，"
                         f"目标偏角 {delta:+.0f}°，转向 {(side or '—').upper()}，"
                         f"车头 {old_heading:.0f}°→{heading:.0f}°，距门 {distance(point,GATE):.3f}")
            throttle = time.monotonic() - started if powered else 0.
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
            if game.gate_speed_band in ("10-19", "20+"):
                last_moving_at = time.monotonic()
            abrupt_stop = (last_moving_at is not None and time.monotonic() - last_moving_at <= 3.
                           and not estimated and not game.gate_pose_estimated)
            stall_throttle = 1.0 if abrupt_stop else (2.2 if distance(point, GATE) > .36 else 1.5)
            if stationary_samples >= 2 and stationary_throttle >= .65:
                if not first_stall_seen:
                    fixes[-1]["stall_evidence"] = await game.capture_evidence(
                        f"police_road_stall_{time.time_ns()}", fresh=False, required=True)
                    first_stall_seen = True
            if stationary_samples >= 2 and stationary_throttle >= stall_throttle:
                if not game.gate_pose_estimated:
                    frame = await game.frame(fresh=True)
                    if stopped_police_meter(reference(frame)):
                        same_obstacle = previous_recovery is not None and distance(previous_recovery["obstacle"], point) < .05
                        await stop_if_driver_in_danger(game, frame, point, blocked_reason="持续给油仍为零速且车位未动",
                                                       repeated_contact=same_obstacle)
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
                        game, initial_pose=(point, heading), blocked=True, on_crossing=crossing_callback,
                    )
                    alignment.extend(corrections)
                    passed_gate = crossing is not None or _mapped_inside_entrance(point)
                    stationary_samples = 0
                    stationary_throttle = 0.
                    stationary_origin = None
                    if passed_gate:
                        alignment_seconds = round(time.monotonic() - alignment_start, 2)
                    continue
                same_contact = previous_recovery is not None and distance(previous_recovery["obstacle"], obstacle) < .05
                if same_contact:
                    await _brake_to_rest(game, "Space")
                    point, heading = await _gate_map_fix(game, phase="alignment")
                    if distance(point, obstacle) > .05:
                        previous_recovery = detour_target = None
                        stationary_samples, stationary_throttle, stationary_origin = 0, 0., None
                        continue
                    obstacle = point
                recovery_started = time.monotonic()
                recovery = {"obstacle": obstacle, "heading": heading, "zero_throttle_seconds": round(stationary_throttle, 2)}
                game.gate_obstacle_recoveries.append(recovery)
                point, heading = await _back_away(game, obstacle, heading, clearance_needed=.045 if same_contact else .030)
                recovery["after_reverse"] = point
                recovery["reverse_clearance"] = _reverse_clearance(obstacle, point, recovery["heading"])
                if _mapped_inside_entrance(point):
                    reentry_reason = "脱困定位发现车辆提前进入营地"
                    continue
                if _straddles_gate(point):
                    continue
                target = approach_target(point) if point[1] > 1.075 else direct_gate_target(point)
                side, detour_target = _recovery_course(point, heading, target, obstacle, previous_recovery)
                detour_heading = heading
                detour_turn = abs(angle_diff_deg(bearing_deg(point, detour_target or target), heading))
                steer_seconds = min(1.05, max(.35, detour_turn / 55.))
                game.ctx.log(f"已倒出净空，持续 W 并向 {side.upper()} 绕过障碍，再直达门口")
                recovery["side"] = side
                point = await _drive_past_road_obstacle(game, point, obstacle, heading, side, steer_seconds)
                recovery["after_detour"] = point
                recovery["cleared"] = _reverse_clearance(obstacle, point, heading) <= -.008
                previous_recovery = recovery
                recovery["seconds"] = round(time.monotonic() - recovery_started, 2)
                point, heading, seated = await _gate_road_pose(game, point)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
    finally:
        if powered:
            await ctl.key_up("w")
    await _brake_to_rest(game, "Space")
    await safe_abort(game, "overworld_v2_gate_approach_timeout", "大地图重新接路后仍持续无进展，两次停车实测未更接近南门",
                     position=point, state={"heading": heading, "speed": game.gate_speed_band, "fixes": fixes,
                                            "road_motion": road_motion.report()})
