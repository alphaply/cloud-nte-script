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
    GATE_HALF_WIDTH,
    _gate_intercept,
    access_road_target,
    beside_roadside_tents,
    forward_steering,
    needs_southern_turn,
)
from .parking import (
    GATE_INSIDE_DEPTH,
    RUNUP_BOUNDS,
    TARGET,
    align_parking,
    align_runup,
    aligned_runup,
    in_parking_area,
    on_entry_line,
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
GATE_MANEUVER_DEPTH = .035
GATE_REVERSE_SECONDS = 1.18
GATE_PILLAR_REVERSE_SECONDS = 2.40
GATE_APPROACH_COMMIT_DEPTH = .130
SOUTH_ROADSIDE_PYLON = (.477, 1.442)
WEST_OF_PYLON = (.395, 1.385)


async def _gate_map_fix(game):
    point, heading = await vehicle_map_fix(game)
    await _anchor_gate_pose(game, point, heading)
    return point, heading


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
    game.gate_last_fix_at = time.monotonic()
    game.gate_pose_estimated = False
    game.gate_speed_band = cruiser_speed_band(pixels)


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
        await game.browser.input.release()
        await stop_if_account_in_use(game, await game.texts(NOTICE_REGION))
        await safe_abort(game, "overworld_v2_driver_hud_lost", "仪表及驾驶操作提示均未确认", position=previous)
    await game.browser.input.key_up("w")
    missing = "车位" if point is None else "黄色箭头朝向"
    game.ctx.log(f"驾驶状态仍在，小地图缺少{missing}，重新标定车位和朝向")
    await _brake_to_rest(game, "Space")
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
    """Require enough clearance for the rear of the car to pass the gate."""
    return INNER_FORK[1] - .10 <= point[1] <= GATE[1] - GATE_INSIDE_DEPTH and abs(point[0] - GATE[0]) <= .080


def _pylon_bypass(point):
    pylon_x, pylon_y = SOUTH_ROADSIDE_PYLON
    if point[1] <= pylon_y:
        return None
    fraction = (point[1] - pylon_y) / (point[1] - GATE[1])
    crossing_x = point[0] + fraction * (GATE[0] - point[0])
    return WEST_OF_PYLON if abs(crossing_x - pylon_x) <= .032 else None


def _approach_target(point, fast):
    return access_road_target(point, fast=fast)


def _in_gate_staging_area(point):
    left, right, _, south = RUNUP_BOUNDS
    return left <= point[0] <= right and GATE[1] - GATE_INSIDE_DEPTH < point[1] <= south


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


async def _stage_north_runup(game, point, heading, *, blocked, alignment):
    if not blocked and aligned_runup(point, heading):
        return point, heading
    before, before_heading = point, heading
    before_evidence = await game.capture_evidence(f"police_gate_align_before_{time.time_ns()}", fresh=True, required=True)
    left, right, _, _ = RUNUP_BOUNDS
    clearance = GATE[1] + GATE_MANEUVER_DEPTH
    if blocked and point[1] <= GATE[1] + GATE_APPROACH_COMMIT_DEPTH:
        clearance = max(clearance, point[1] + .010)
    ctl = game.browser.input
    for _ in range(2):
        remaining = clearance - point[1]
        if remaining <= 0:
            break
        yaw = angle_diff_deg(heading, 0.)
        back_x = point[0] - remaining * math.tan(math.radians(yaw))
        if abs(yaw) > 75. or not (left <= back_x <= right and _in_gate_staging_area(point)):
            break
        seconds = GATE_PILLAR_REVERSE_SECONDS if remaining > .024 else GATE_REVERSE_SECONDS
        game.last_parked_world_map = None
        await ctl.hold("s", seconds)
        await _brake_to_rest(game, "Space")
        after, after_heading = await _gate_map_fix(game)
        alignment.append({"from": point, "from_heading": heading, "to": after, "to_heading": after_heading,
                          "reverse_held_seconds": seconds, "steer": None})
        game.ctx.log(f"南门回撤 S {seconds:.2f} 秒，已刹停，车位 {after[0]:.4f},{after[1]:.4f}，车头 {after_heading:.1f}°")
        point, heading = after, after_heading
    if point[1] < clearance or not _in_gate_staging_area(point):
        await safe_abort(game, "overworld_v2_gate_alignment", "回撤后未确认南门外有对位空间",
                         position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                         capture_map=True)
    point, heading, moves = await align_runup(game)
    alignment.append({"from": before, "from_heading": before_heading, "to": point, "to_heading": heading,
                      "runup_moves": moves, "before_evidence": before_evidence})
    if not aligned_runup(point, heading):
        await safe_abort(game, "overworld_v2_gate_alignment", "未确认车头朝北并对准南门停车目标",
                         position=point, state={"heading": heading, "speed": "zero", "alignment": alignment},
                         capture_map=True)
    await _anchor_gate_pose(game, point, heading)
    alignment[-1]["after_evidence"] = await game.capture_evidence(
        f"police_gate_align_after_{time.time_ns()}", fresh=True, required=True,
    )
    return point, heading


async def _align_and_cross(game, *, initial_pose=None, blocked=False, on_crossing=None, retries=2):
    """Confirm a straight northbound launch and use a stopped map fix to verify full clearance."""
    ctl = game.browser.input
    if initial_pose is None:
        await _brake_to_rest(game, "Space")
        point, heading = await _gate_map_fix(game)
        if _mapped_inside_entrance(point):
            await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "停车定位发现车辆尚未摆正便驶入营地",
                             position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
    else:
        point, heading = initial_pose
    if _mapped_inside_entrance(point) or not _in_gate_staging_area(point):
        return point, heading, None, []

    alignment = []
    speed_rank = {"10-19": 1, "20+": 2}
    while True:
        point, heading = await _stage_north_runup(game, point, heading, blocked=blocked, alignment=alignment)
        launch, launch_heading = point, heading
        crossing_speed = fastest = speed_frame = None
        missing_meter = missed_line = zero_samples = 0
        stopped_by = "加速窗口结束"
        stalled_origin = point
        started = time.monotonic()
        if getattr(game, "police_first_gas_at", None) is None:
            game.police_first_gas_at = started
        depth = point[1] - GATE[1]
        runup_seconds = 1.05 + 46. * depth
        game.ctx.log(f"已对准南门北向直行线，车头 {heading:.1f}°，距门线 {depth:.3f}，给油最多 {runup_seconds:.2f} 秒")
        game.last_parked_world_map = None
        try:
            await ctl.key_down("w")
            async with asyncio.timeout(runup_seconds):
                await asyncio.sleep(.55)
                while True:
                    fix, yaw, seated = await read_vehicle_pose(game, last_position=point, use_drive_help=missing_meter >= 2)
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
                        fastest, speed_frame = speed, await game.frame(fresh=False)
                    if fix is not None:
                        point = fix
                    off_axis = ((yaw is not None and abs(angle_diff_deg(yaw, 0.)) > 8.)
                                or (fix is not None and abs(fix[0] - TARGET[0]) > .014))
                    missed_line = missed_line + 1 if off_axis else 0
                    if missed_line >= 2:
                        stopped_by = "新画面连续显示偏出北向直行线"
                        break
                    if fix is not None and not off_axis and _mapped_inside_entrance(fix):
                        crossing_speed = speed
                        stopped_by = "小地图显示整车过门"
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
        point, heading = await _gate_map_fix(game)
        if (_mapped_inside_entrance(point) and abs(point[0] - TARGET[0]) <= .018
                and _crossed_south_gate(launch, point)):
            break
        if retries <= 0 or not _in_gate_staging_area(point):
            await safe_abort(game, "overworld_v2_gate_crossing_unconfirmed", "北向起步后未确认整车通过南门",
                             position=point, state={"heading": heading, "speed": fastest, "alignment": alignment,
                                                    "stopped_by": stopped_by}, capture_map=True)
        retries -= 1
        blocked = True
        game.ctx.log("停稳后地图显示车辆未完全进门，回撤后重新对准北向直行线")

    seat_at = getattr(game, "police_seated_at", None)
    crossing = {"from": launch, "launch_heading": launch_heading, "to": point, "at": crossed_at, "speed_band": crossing_speed,
                "position_source": "map", "fastest_speed_band": fastest, "fast_entry_verified": fastest is not None,
                "throttle_seconds": round(crossed_at - started, 3), "throttle_stop": stopped_by,
                "seat_to_gate_seconds": round(crossed_at - seat_at, 3) if seat_at else None,
                "evidence": await game.capture_evidence(f"police_crossing_{time.time_ns()}", fresh=True, required=True)}
    if speed_frame is not None:
        crossing["speed_evidence"] = await game.capture_evidence(
            f"police_gate_speed_{time.time_ns()}", frame=speed_frame, required=True,
        )
    if on_crossing is not None:
        on_crossing(crossing)
    game.ctx.log(f"已用大地图确认整车通过南门，进门最高读取速度档 {fastest or '未达到 10+'}")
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
        await _brake_to_rest(game, "Space")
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
    passed_gate = _mapped_inside_entrance(point)
    crossing = None
    if reposition_gate and not passed_gate:
        if not _in_gate_staging_area(point):
            await safe_abort(game, "overworld_v2_gate_reposition_area", "当前车辆超出南门现场摆正范围",
                             position=point, state={"heading": heading}, capture_map=True)
        point, heading, crossing, alignment = await _align_and_cross(
            game, initial_pose=(point, heading), on_crossing=on_crossing,
        )
        passed_gate = crossing is not None or _mapped_inside_entrance(point)
        alignment_seconds = round(time.monotonic() - alignment_start, 2)
    game.gate_pose_estimated = False
    powered = False
    last_doorway_check = None
    approach_deadline = time.monotonic() + 115.
    try:
        while time.monotonic() < approach_deadline:
            estimated = game.gate_pose_estimated
            game.gate_pose_estimated = False
            if passed_gate and not estimated and point[1] <= GATE[1] - GATE_INSIDE_DEPTH:
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _stop_for_parking(game, point, heading)
                point, heading, parking_moves = await align_parking(game)
                game.ctx.log(f"警车已在门内红框停稳，车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°")
                evidence = await game.capture_evidence(f"police_fixed_gate_{time.time_ns()}", fresh=True, required=True)
                parked_map = getattr(game, "last_parked_world_map", None)
                map_evidence = (await game.capture_evidence(f"police_gate_map_{time.time_ns()}", frame=parked_map[2])
                                if parked_map and distance(point, parked_map[1]) <= .003 else None)
                return {"gate": point, "heading": heading, "fixes": fixes, "evidence": evidence,
                        "parking_moves": parking_moves,
                        "map_evidence": map_evidence,
                        "crossing": crossing, "stopped": True, "stopped_at": time.monotonic(),
                        "alignment_seconds": alignment_seconds, "alignment": alignment}
            ahead = point[1] - GATE[1]
            ready_to_stage = _in_gate_staging_area(point) and ahead <= GATE_APPROACH_COMMIT_DEPTH
            if (not passed_gate and ready_to_stage
                    and (not estimated or last_doorway_check is None or time.monotonic() - last_doorway_check >= 3.)):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                point, heading, crossing, alignment = await _align_and_cross(game, on_crossing=on_crossing)
                last_doorway_check = time.monotonic()
                passed_gate = crossing is not None or _mapped_inside_entrance(point)
                stationary_samples = 0
                stationary_throttle = 0.
                stationary_origin = None
                if passed_gate:
                    alignment_seconds = round(time.monotonic() - alignment_start, 2)
                continue
            intercept = None if passed_gate else _gate_intercept(point, heading)
            target = TARGET if passed_gate else _approach_target(point, game.gate_speed_band == "20+")
            if not passed_gate and 0. < ahead <= .16:
                target = (TARGET[0], GATE[1] + .070)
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
                speed_cap = ("10-19", "20+") if turning_south or distance(point, GATE) <= .22 else ("20+",)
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
            if not passed_gate and not game.gate_pose_estimated and not relocated and _mapped_inside_entrance(point):
                if powered:
                    await ctl.key_up("w")
                    powered = False
                await _brake_to_rest(game, "Space")
                point, heading = await _gate_map_fix(game)
                if _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "尚未摆正便驶过南门",
                                     position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
                continue
            yaw_change = angle_diff_deg(heading, old_heading)
            fixes.append({"point": point, "heading": heading, "turn": round(delta,1), "target": target,
                          "projected_gate_offset": intercept, "steer": side, "yaw_change": round(yaw_change,1)})
            phase = "门内驶向停车区" if passed_gate else ("公路南侧调头" if turning_south else "入口土路")
            drive_action = "给油" if powered or throttle else "收油"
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
                if _in_gate_staging_area(point):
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
                if _mapped_inside_entrance(point):
                    await safe_abort(game, "overworld_v2_gate_unplanned_crossing", "脱困定位发现车辆提前进入营地",
                                     position=point, state={"heading": heading, "speed": "zero"}, capture_map=True)
                if _in_gate_staging_area(point):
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
                     position=point, state={"heading": heading, "speed": game.gate_speed_band, "fixes": fixes})
