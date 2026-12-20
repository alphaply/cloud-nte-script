"""Drive from the roadside pickup to the stop in the two player demonstrations."""

import asyncio
import math
import time

import numpy as np

from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.common.minimap import (
    VEHICLE_CENTER,
    VEHICLE_MINIMAP,
    vehicle_minimap_gray,
)
from cloud_nte.game.modules.overworld.overworld_patrol import arrow
from cloud_nte.runtime.browser import TaskError

from .departure import westbound_pickup
from .parking import DOORSTEP, align_parking
from .routes import angle_diff_deg, bearing_deg, distance, path_progress, segment_progress
from .south_gate import _parking_hud_after_map
from .speed_control import ImpactPause, control_lead, dashboard_kmh
from .vehicle_control import (
    _brake_to_rest,
    _roadside_pose,
    driving_sample,
    limit_gate_map_reads,
    patrol_start_taps,
    pulse_throttle,
    vehicle_map_fix,
)
from .vision import (
    CAMP_MINIMAP_PIXELS_PER_UNIT,
    SOUTH_GATE_LANDMARK,
    _vehicle_landmark_offset,
    cruiser_speed_band,
    driving_gate_offset,
    moving_gate_position,
    police_driver_meter,
)

DOORSTEP_ROUTE = "south-gate-doorstep-west-8"
# The third drive turned from the yellow centre line here. Its approach leaves
# a lane of turning room before the right shoulder, even from an angled pickup.
ROAD_TURN = (.150, 1.646)
FENCE_SHOULDER = 8. / CAMP_MINIMAP_PIXELS_PER_UNIT
FENCE_EDGE_Y = ROAD_TURN[1] - FENCE_SHOULDER
# A loose panel can still ride up against the car 1.3 minimap pixels past the
# shoulder. Allow one measured straight backoff (about two pixels) to clear it.
FENCE_CLEAR_Y = FENCE_EDGE_Y - 2. / CAMP_MINIMAP_PIXELS_PER_UNIT
# The successful approaches passed north of the first tree, then east of the
# second trunk at (.501, 1.087) before straightening on the gate's dirt road.
# Pass west of the trunks seen at (.213, 1.358) and (.237, 1.317).
SLOPE = ((.102, 1.466), (.173, 1.347), (.302, 1.217), (.355, 1.191), (.426, 1.143), (.461, 1.123),
         (.485, 1.106), (.505, 1.092), (.519, 1.080), (.5237, 1.059), DOORSTEP.point)
MAP_UNITS_PER_KMH_SECOND = .00084
# The arrow covers the gate icon on the final straight. At a .013 margin the
# third drive's stopped world map still placed the car .0078 inside the target.
DOORSTEP_BRAKE_MARGIN = .019
MINIMAP = VEHICLE_MINIMAP
METER = (830, 940, 214, 72)


def _road_heading(point):
    return max(241., min(279., bearing_deg(point, ROAD_TURN) % 360.))


async def launch_toward_west(game, pose):
    point, heading = pose
    if not westbound_pickup(point, heading):
        raise TaskError("overworld_v2_reference_spawn", "本轮警车不在西向路肩起点",
                        details={"position": point, "heading": heading})
    game.police_pickup_position = point
    game.police_first_gas_at = time.monotonic()
    aim = _road_heading(point)
    error = angle_diff_deg(aim, heading)
    steer = ("d" if error > 0 else "a") if abs(error) > 4.5 else None
    steer_seconds = min(.67, abs(error) / 45.) if steer else 0.
    await pulse_throttle(game, 1.15, 0., steer_key=steer, steer_seconds=steer_seconds)
    game.ctx.log(f"沿公路向西起步，车头 {heading:.1f}°，驶向车道内侧 {aim:.1f}°")
    return {"point": point, "heading": heading, "target_heading": aim,
            "steer_key": steer, "steer_seconds": steer_seconds}


def _slope_aim(point):
    # Look through the bend early enough to finish turning before the gate.
    projections = [segment_progress(point, a, b) for a, b in zip(SLOPE, SLOPE[1:])]
    index = min(range(len(projections)), key=lambda i: projections[i]["deviation"])
    start = projections[index]["closest"]
    lead = .075 if point[0] < .45 else .030
    for end in SLOPE[index + 1:]:
        length = distance(start, end)
        if lead < length:
            return tuple(a + lead / length * (b - a) for a, b in zip(start, end))
        lead -= length
        start = end
    return DOORSTEP.point


def _northbound_aim(point):
    """Keep the west-side climb centered before entering the slope.

    The road is narrow at the fence. Heading alone can leave a car several
    pixels east of the recorded centerline while still reporting a small yaw
    error, so apply a bounded lateral correction from the measured position.
    """
    aim = bearing_deg(point, SLOPE[0])
    lateral = point[0] - SLOPE[0][0]
    if abs(lateral) > .0075:
        correction = min(12., (abs(lateral) - .0075) * 1800.)
        aim += -correction if lateral > 0 else correction
    return aim


def _slope_speed_limit(stage, point, desired_speed, error):
    """Keep the gate approach below the rollover speed at its two bends."""
    if stage == "帐篷西侧向北":
        return min(desired_speed, 32.)
    if stage == "上坡":
        # The lower slope crosses a tree line at the same point where a
        # small heading error can throw the car onto the shoulder. Keep this
        # whole transition below the speed that allowed the second WebUI
        # run to leave the recorded lane.
        if .30 <= point[0] < .405 and 1.18 <= point[1] <= 1.25:
            desired_speed = min(desired_speed, 30.)
        elif point[0] >= .405:
            desired_speed = min(desired_speed, 31.)
        elif point[0] >= .34:
            desired_speed = min(desired_speed, 38.)
    if stage in ("上坡", "门前") and abs(error) >= 45.:
        return min(desired_speed, 18.)
    return desired_speed


def _slope_turn_guard(stage, error, speed):
    """Brake before steering when a fast car is pointed away from the lane."""
    return stage in ("帐篷西侧向北", "上坡", "门前") and abs(error) >= 45. and speed > 18.


def _position_fix(pixels):
    paired = moving_gate_position(pixels)
    if paired is not None:
        return paired
    mini = vehicle_minimap_gray(pixels)
    # Use the same icon centres and measured zoom as the paired fix.
    scale = CAMP_MINIMAP_PIXELS_PER_UNIT
    for name, center in ((SOUTH_GATE_LANDMARK, (.5240, 1.0033)), ("road_race_flag.png", (.273, 1.54))):
        offset = _vehicle_landmark_offset(mini, name)
        if offset is None and name == SOUTH_GATE_LANDMARK:
            offset = driving_gate_offset(mini)
        if offset is not None:
            return center[0] - offset[0] / scale, center[1] - offset[1] / scale
    return None


def _course(stage, point, heading, advance=0.):
    if stage == "公路直行" and point[0] <= ROAD_TURN[0] + .005 + advance:
        stage = "帐篷西端右转"
    if stage == "帐篷西端右转" and abs(angle_diff_deg(0., heading)) < 14.:
        stage = "帐篷西侧向北"
    if stage == "帐篷西侧向北" and point[1] <= SLOPE[0][1]:
        stage = "上坡"
    if stage == "公路直行":
        return stage, _road_heading(point), 40.
    if stage == "帐篷西端右转":
        return stage, 0., 43.
    if stage == "帐篷西侧向北":
        # Keep the northbound leg on the existing slope axis.  A car that
        # reaches the fence a few pixels too far east can otherwise hold a
        # due-north heading and remain pressed against the panel.
        return stage, _northbound_aim(point), 32.
    if point[1] > 1.125:
        return stage, bearing_deg(point, _slope_aim(point)), 43. if point[0] >= .405 else 54.
    ahead = point[1] - DOORSTEP.point[1]
    return "门前", bearing_deg(point, _slope_aim(point)), min(35., max(9., ahead * 300.))


def _slope_obstacle(point):
    lane = path_progress(point, SLOPE)
    if (.30 <= point[0] <= .38 and 1.18 <= point[1] <= 1.25
            and lane["deviation"] > .012):
        return "lower_slope_off_lane"
    if .320 < point[0] < .385 and 1.145 < point[1] < 1.197:
        return "middle_tree"
    if .385 <= point[0] <= .445 and 1.14 < point[1] < 1.19:
        return "upper_approach"
    if .445 < point[0] < .53 and 1.08 < point[1] < 1.17:
        return "upper_bend"
    return None


def _at_fence(stage, point, heading):
    # Only back into the lane we just crossed, never out of the woods.
    return (stage in ("帐篷西端右转", "帐篷西侧向北")
            and abs(angle_diff_deg(0., heading)) <= 20.
            and abs(point[0] - SLOPE[0][0]) <= FENCE_SHOULDER
            and FENCE_CLEAR_Y <= point[1] <= ROAD_TURN[1])


def _past_fence(stage, point, heading):
    # Keep power through the panel. A car already turning into the trees
    # still needs the impact pause as soon as it leaves the shoulder.
    return stage in ("上坡", "门前") or (
        stage == "帐篷西侧向北" and point[1] < FENCE_EDGE_Y and not _at_fence(stage, point, heading)
    )


async def _fence_pose(game):
    parked = await _brake_to_rest(game, "Space")
    point = _position_fix(parked)
    yaw = arrow(parked, VEHICLE_CENTER, refine_north=True)
    if point is not None and yaw is not None:
        return point, math.degrees(yaw) % 360.
    # At the rail the police badge can cover the race flag completely.
    return await _road_map_pose(game)


async def _road_map_pose(game):
    game.gate_map_phase = "road"
    try:
        return await vehicle_map_fix(game)
    finally:
        game.gate_map_phase = "driving"


async def _back_from_fence(game, stage):
    ctl = game.browser.input
    await ctl.release()
    before, yaw = await _fence_pose(game)
    if not _at_fence(stage, before, yaw):
        return None
    game.ctx.log("铁网口持续给油无位移，沿车身直退一次，停车核对路肩位置")
    await ctl.hold("s", 1.)
    after, heading = await _fence_pose(game)
    game.gate_obstacle_recoveries.append({"obstacle": "fence", "before": before, "after": after,
                                         "heading_before": yaw, "heading_after": heading})
    if after[1] - before[1] < .006 or abs(angle_diff_deg(0., heading)) > 20.:
        return None
    return after, heading


async def _back_from_slope_tree(game):
    from .driving import recover_from_stuck

    await game.browser.input.release()
    await _brake_to_rest(game, "Space")
    game.gate_map_phase = "recovery"
    try:
        before, heading = await vehicle_map_fix(game)
        obstacle = _slope_obstacle(before)
        if not obstacle:
            return None
        near_gate_tree = before[0] >= .489 and before[1] <= 1.104
        if obstacle == "lower_slope_off_lane":
            lane = path_progress(before, SLOPE)
            aim = bearing_deg(before, lane["closest"])
            game.ctx.log("上坡已偏离记录车道，先沿安全点方向倒出并重新读大地图")
            await recover_from_stuck(
                game, 1, turn_error=angle_diff_deg(aim, heading),
                reverse_sec=1.8, steer_while_reversing=True,
            )
        elif obstacle == "middle_tree":
            game.ctx.log("地图已确认坡中斜树位置，倒出车头后从树的东南侧接回上坡路")
            await recover_from_stuck(game, 1, turn_error=angle_diff_deg(95., heading), reverse_sec=1.6)
        elif near_gate_tree:
            game.ctx.log("门外树旁已核对车位，先直退，倒挡后段把车头转向右侧土路")
            await recover_from_stuck(game, 1, turn_error=angle_diff_deg(80., heading), reverse_sec=2.)
        else:
            game.ctx.log("上坡末弯停车地图已确认，短倒留出车头向北转弯的空间")
            await recover_from_stuck(game, 1, turn_error=angle_diff_deg(0., heading),
                                     reverse_sec=1.2, steer_while_reversing=True)
        point, new_heading = await vehicle_map_fix(game)
        game.gate_obstacle_recoveries.append({"obstacle": obstacle, "before": before, "after": point,
                                             "heading_before": heading, "heading_after": new_heading})
        if (distance(before, point) < .006
                or (obstacle == "lower_slope_off_lane"
                    and path_progress(point, SLOPE)["deviation"] > .012)):
            return None
        return point, new_heading
    finally:
        game.gate_map_phase = "driving"


async def _drive_slope(game, launch):
    ctl = game.browser.input
    source = VideoTileSource(game, capture_key="__ntePoliceSlope")
    source.set_extra_regions({"map": MINIMAP, "speed": METER}, include_combat=False)
    pixels = np.zeros((1012, 1044, 3), dtype=np.uint8)
    point, heading = launch["point"], launch["heading"]
    speed = 10.
    peak = 0
    stage = "公路直行"
    started = previous = last_yaw = last_speed = last_log = time.monotonic()
    impact = ImpactPause()
    period = .12
    stalled_power = 0.
    last_driver = started
    recovered_obstacles = set()
    launch_retries = 0
    trace = game.gate_approach_fixes
    try:
        deadline = started + 65.
        while time.monotonic() < deadline:
            sample, resumed = await driving_sample(game, source, previous, point)
            if resumed:
                await _brake_to_rest(game, "Space")
                point, heading = await _road_map_pose(game)
                deadline += time.monotonic() - previous
                previous = last_driver = last_yaw = last_speed = time.monotonic()
                speed = stalled_power = 0.
                impact = ImpactPause()
                continue
            now = time.monotonic()
            if sample is None:
                await asyncio.sleep(.05)
                continue
            for name, (x, y, w, h) in (("map", MINIMAP), ("speed", METER)):
                pixels[y:y+h, x:x+w] = sample.tile(name)
            dt = min(now - previous, 1.)
            previous = now
            measured_yaw = arrow(pixels, VEHICLE_CENTER, refine_north=True)
            old_heading = heading
            if measured_yaw is not None:
                heading = math.degrees(measured_yaw) % 360.
            band = cruiser_speed_band(pixels)
            kmh = dashboard_kmh(pixels, band)
            if kmh is not None:
                last_speed = now
                speed = kmh
                peak = max(peak, kmh)
            elif now - last_speed > .6:
                speed = {"zero": 0., "1-9": 6., "10-19": 15., "20+": max(25., speed)}.get(band, speed)
            if band != "unknown" or kmh is not None or police_driver_meter(pixels):
                last_driver = now
            if now - last_driver > 1.8:
                raise TaskError("overworld_v2_driver_hud_lost", "上坡途中驾驶仪表消失", details={"position": point})
            yaw_change = angle_diff_deg(heading, old_heading)
            yaw = math.radians(old_heading + yaw_change * .5)
            step = speed * MAP_UNITS_PER_KMH_SECOND * dt
            point = point[0] + math.sin(yaw) * step, point[1] - math.cos(yaw) * step
            fix = _position_fix(pixels)
            if fix is not None and distance(point, fix) <= .14:
                # Smooth single-pixel icon quantization across steering samples.
                point = tuple(a + .35 * (b - a) for a, b in zip(point, fix))
            period += .25 * (dt - period)
            advance = control_lead(speed, period, time.monotonic() - sample.captured_at, MAP_UNITS_PER_KMH_SECOND)
            stage, aim, desired_speed = _course(stage, point, heading, advance)
            game.gate_drive_stage = stage
            if stage in ("上坡", "门前"):
                lane = path_progress(point, SLOPE)
                if lane["deviation"] > .010:
                    # Rejoin the measured centerline before steering toward
                    # the next waypoint. This catches a lateral jump while
                    # the car still has enough room to recover.
                    aim = bearing_deg(point, lane["closest"])
                    desired_speed = min(desired_speed, 18. if lane["deviation"] > .014 else 24.)
                    if now - last_log >= .8:
                        game.ctx.log(f"{stage}偏离记录坡线 {lane['deviation']:.3f}，回指安全点，限速 {desired_speed:.0f}")
            if stage == "门前" and point[1] <= DOORSTEP.point[1] + DOORSTEP_BRAKE_MARGIN + max(.003, speed * .00038):
                break
            if speed > 5.:
                stalled_power = 0.
            elif "w" in ctl.held:
                # Count the command held over the preceding frame, excluding ImpactPause.
                stalled_power += dt
            if stalled_power > 3.2:
                if (stage == "公路直行" and distance(point, launch["point"]) < .045
                        and launch_retries < 2 and westbound_pickup(point, heading)):
                    launch_retries += 1
                    await ctl.release()
                    await _brake_to_rest(game, "Space")
                    if launch_retries == 1:
                        game.ctx.log("公路起步零速，重新挂前进挡，短按油门起步")
                        await patrol_start_taps(ctl, count=5)
                    else:
                        game.ctx.log("公路起步仍受阻，倒出车距后向右错开前车")
                        await ctl.hold("s", 1.45)
                        parked = await _brake_to_rest(game, "Space")
                        pose = _roadside_pose(parked)
                        if pose and distance(point, pose[0]) < .09:
                            point, heading = pose
                        await pulse_throttle(game, .9, 0., steer_key="d", steer_seconds=.45)
                    stalled_power = 0.
                    previous = last_driver = last_yaw = last_speed = time.monotonic()
                    continue
                obstacle = "fence" if _at_fence(stage, point, heading) else _slope_obstacle(point)
                if obstacle and obstacle not in recovered_obstacles:
                    recovered_obstacles.add(obstacle)
                    settled = (await _back_from_fence(game, stage) if obstacle == "fence"
                               else await _back_from_slope_tree(game))
                    if settled is not None:
                        point, heading = settled
                        speed = 0.
                        stalled_power = 0.
                        previous = last_driver = last_yaw = last_speed = time.monotonic()
                        continue
                    if game.gate_obstacle_recoveries and game.gate_obstacle_recoveries[-1]["obstacle"] == obstacle:
                        fix = game.gate_obstacle_recoveries[-1]
                        raise TaskError("overworld_v2_road_stalled", "倒车后未确认足够的起步空间或朝向",
                                        details={"position": fix["after"], "map_pose": {
                                            "position": fix["after"], "heading": fix["heading_after"]}})
                raise TaskError("overworld_v2_road_stalled", "持续给油仍停在原地", details={"position": point})
            lead_yaw = 0.
            if measured_yaw is not None:
                lead_yaw = max(-18., min(18., .22 * yaw_change / max(.08, now - last_yaw)))
                last_yaw = now
            error = angle_diff_deg(aim, heading + lead_yaw)
            desired_speed = _slope_speed_limit(stage, point, desired_speed, error)
            turn_guard = _slope_turn_guard(stage, error, speed)
            if abs(error) > 42. and stage != "帐篷西端右转":
                desired_speed = min(desired_speed, 24.)
            steer = ("d" if error > 0 else "a") if (
                not turn_guard and abs(error) > 4.5 and now - last_yaw < .65
            ) else None
            keys = set()
            if turn_guard:
                # Steering while braking at speed is what sent the car onto
                # the grass in the overturned live frame. Release A/D until
                # the speed is below the bounded turning threshold.
                keys.add("Space")
                if now - last_log >= .8:
                    game.ctx.log(f"{stage}大角度偏航 {error:.0f}°，先刹车降速再转向")
            elif steer is not None:
                keys.add(steer)
            coast = _past_fence(stage, point, heading) and impact.coasting(now, kmh, braking="Space" in ctl.held)
            if speed < desired_speed or ("w" in ctl.held and speed < desired_speed + 3.):
                if not coast:
                    keys.add("w")
            elif speed >= desired_speed + 13.:
                keys.add("Space")
            for key in sorted(ctl.held - keys):
                await ctl.key_up(key)
            for key in sorted(keys - ctl.held):
                await ctl.key_down(key)
            if now - last_log >= .8:
                trace.append({"point": point, "heading": heading, "speed_kmh": kmh, "band": band, "stage": stage,
                              "target_heading": aim, "keys": sorted(keys), "seconds": round(now - started, 2)})
                game.ctx.log(f"{stage}，车位 {point[0]:.3f},{point[1]:.3f}，车头 {heading:.0f}°，"
                             f"目标 {aim:.0f}°，仪表 {kmh if kmh is not None else band}")
                last_log = now
            await asyncio.sleep(.12)
        else:
            raise TaskError("overworld_v2_gate_approach_timeout", "上坡路段超时", details={"position": point})
    except TaskError as exc:
        exc.details.update(peak_speed_kmh=peak, drive_trace=trace.copy())
        raise
    finally:
        await ctl.release()
        await source.close()
    return peak


@limit_gate_map_reads
async def drive_to_doorstep(game, launch):
    started = time.monotonic()
    peak = await _drive_slope(game, launch)
    game.gate_drive_stage = "门口停车"
    await _brake_to_rest(game, "Space")
    game.gate_map_phase = "final"
    try:
        point, heading = await vehicle_map_fix(game)
    finally:
        game.gate_map_phase = "driving"
    game.ctx.log(f"门口首次停车实测 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°")
    first_map = game.last_parked_world_map
    try:
        point, heading, moves = await align_parking(game, tracked_pose=(point, heading), entrance=True, parking_target=DOORSTEP)
    except TaskError as exc:
        exc.details.update(first_parked_position=point, first_parked_heading=heading, peak_speed_kmh=peak,
                           drive_trace=game.gate_approach_fixes.copy())
        if first_map is not None:
            exc.details["first_parked_map"] = await game.capture_evidence(
                f"police_doorstep_first_map_{time.time_ns()}", frame=first_map[2], required=True)
        raise
    frame, band = await _parking_hud_after_map(game)
    parked_map = game.last_parked_world_map
    if band != "zero" or not parked_map or parked_map[0] < started or parked_map[1] != point:
        raise TaskError("overworld_v2_gate_stop_unconfirmed", "门口停车缺少本轮零速仪表或对应的放大地图",
                        details={"position": point, "heading": heading, "speed_band": band})
    stamp = time.time_ns()
    scene = await game.capture_evidence(f"police_doorstep_{stamp}", frame=frame, required=True)
    map_scene = await game.capture_evidence(f"police_doorstep_map_{stamp}", frame=parked_map[2], required=True)
    return {"gate": point, "heading": heading, "target": DOORSTEP.point, "position_tolerance": DOORSTEP.radius,
            "position_error": distance(point, DOORSTEP.point), "stopped": True, "stopped_at": time.monotonic(),
            "evidence": scene, "map_evidence": map_scene, "parking_moves": moves, "peak_speed_kmh": peak,
            "fixes": game.gate_approach_fixes}
