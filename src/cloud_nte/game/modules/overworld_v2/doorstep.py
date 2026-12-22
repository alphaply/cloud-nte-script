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
from .routes import SOUTH_APPROACH, angle_diff_deg, bearing_deg, distance, path_progress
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

DOORSTEP_ROUTE = "south-gate-doorstep-dirt-2"
# The third drive turned from the yellow centre line here. Its approach leaves
# a lane of turning room before the right shoulder, even from an angled pickup.
ROAD_TURN = (.150, 1.646)
# Start the right turn one minimap pixel earlier. The gap just east of
# the chevron cleared the rail on both approaches. Hitting the sign head-on
# left the cruiser pinned under a broken fence panel.
FENCE_TURN_X = ROAD_TURN[0] + .005 + 1. / CAMP_MINIMAP_PIXELS_PER_UNIT
FENCE_RETRIES = 2
FENCE_SHOULDER = 8. / CAMP_MINIMAP_PIXELS_PER_UNIT
FENCE_EDGE_Y = ROAD_TURN[1] - FENCE_SHOULDER
# A loose panel can still ride up against the car 1.3 minimap pixels past the
# shoulder. Measure each straight backoff before committing to another approach.
FENCE_CLEAR_Y = FENCE_EDGE_Y - 2. / CAMP_MINIMAP_PIXELS_PER_UNIT
# Turn east below the trees, then pass between the last pine and the
# tent rope. Join the south road west of the tower and follow its bend north.
SLOPE = (
    (.102, 1.496), (.132, 1.462), (.168, 1.456), (.192, 1.448),
    (.230, 1.423), (.266, 1.409), (.302, 1.399), *SOUTH_APPROACH[2:4],
    (.504, 1.300), (.539, 1.265), (.553, 1.210), (.546, 1.145),
    (.531, 1.075), (.5237, 1.040), DOORSTEP.point,
)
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
    # Keep a forward target even when off the line. Steering directly to the
    # projection reverses the correction by 180 degrees when crossing it.
    lane = path_progress(point, SLOPE)
    start = lane["closest"]
    lead = .052 if point[1] > 1.195 else .035
    for end in SLOPE[lane["segment_index"] + 1:]:
        length = distance(start, end)
        if lead < length:
            target = tuple(a + lead / length * (b - a) for a, b in zip(start, end))
            return target, lane["deviation"]
        lead -= length
        start = end
    return DOORSTEP.point, lane["deviation"]


def _northbound_aim(point):
    """Keep the west-side climb centered before entering the slope.

    The road is narrow at the fence. Heading alone can leave a car several
    pixels east of the recorded centerline while still reporting a small yaw
    error, so apply a bounded lateral correction from the measured position.
    """
    # As we reach the bend, a few pixels of lateral error must not demand
    # a sharp turn away from the climb just before turning right.
    aim = bearing_deg(point, (SLOPE[0][0], min(SLOPE[0][1], point[1] - .065)))
    lateral = point[0] - SLOPE[0][0]
    if abs(lateral) > .0075:
        correction = min(12., (abs(lateral) - .0075) * 1800.)
        aim += -correction if lateral > 0 else correction
    return aim


def _slope_speed_limit(stage, point, desired_speed, error):
    """Keep the gate approach below the rollover speed at its two bends."""
    if stage == "帐篷西侧向北":
        return min(desired_speed, 24. if point[1] <= 1.54 else 32.)
    if stage == "上坡":
        desired_speed = min(desired_speed, 23. if point[0] < .26 else 32.)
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
    if stage == "公路直行" and point[0] <= FENCE_TURN_X + advance:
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
    target, deviation = _slope_aim(point)
    desired_speed = 43. if point[0] >= .405 else 54.
    if point[1] <= 1.125:
        stage = "门前"
        ahead = point[1] - DOORSTEP.point[1]
        desired_speed = min(35., max(9., ahead * 300.))
    if deviation > .010:
        desired_speed = min(desired_speed, 18. if deviation > .014 else 24.)
    return stage, bearing_deg(point, target), desired_speed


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
    # One second from rest moved only .0024 at the broken panel. Use
    # the extra run-up only when there is room before the road center.
    reverse_seconds = 1.6 if ROAD_TURN[1] - before[1] >= .024 else 1.
    await ctl.hold("s", reverse_seconds)
    after, heading = await _fence_pose(game)
    game.gate_obstacle_recoveries.append({"obstacle": "fence", "before": before, "after": after,
                                         "heading_before": yaw, "heading_after": heading})
    if (after[1] - before[1] < .006 or after[1] > ROAD_TURN[1] + .015
            or abs(after[0] - SLOPE[0][0]) > FENCE_SHOULDER or abs(angle_diff_deg(0., heading)) > 20.):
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


def _turn_seconds(error, speed):
    # Allow the measured 1.6 s road turn and 1.7 s uphill bend, but don't
    # hold a small correction through a second of delayed steering feedback.
    return min(1.85, .42 + abs(error) / 55. + (.4 if speed < 20. else 0.))


class _ApproachSteering:
    """Bound one continuous turn independently of the next video sample."""

    def __init__(self, ctl):
        self.ctl = ctl
        self.task = None
        self.resume_at = 0.
        self.limits = 0

    async def _release(self, side, seconds):
        expired = False
        try:
            async with asyncio.timeout(seconds):
                await self.done.wait()
        except TimeoutError:
            expired = True
            self.done.set()
            self.limits += 1
            self.resume_at = time.monotonic() + .45
        if side in self.ctl.held:
            await self.ctl.key_up(side)
        if expired and "w" in self.ctl.held:
            await self.ctl.key_up("w")

    async def stop(self):
        if self.task is not None:
            self.done.set()
            await self.task
            self.task = None

    async def apply(self, keys, error, speed, captured_at):
        side = next(iter(keys & {"a", "d"}), None)
        if self.task is not None and (side != self.side or self.done.is_set() or self.side not in self.ctl.held):
            await self.stop()
        if captured_at < self.resume_at:
            # A late frame can still show the pre-turn heading. Coast until
            # fresh feedback arrives, always allowing an immediate brake.
            keys = keys - {"a", "d", "w"}
            side = None
        for key in sorted(self.ctl.held - keys):
            await self.ctl.key_up(key)
        for key in sorted(keys - self.ctl.held):
            await self.ctl.key_down(key)
            if key == side:
                self.side = side
                self.done = asyncio.Event()
                self.task = asyncio.create_task(self._release(side, _turn_seconds(error, speed)))
        return keys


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
    recovery_counts = {}
    launch_retries = 0
    trace = game.gate_approach_fixes
    steering = _ApproachSteering(ctl)
    try:
        deadline = started + 65.
        while time.monotonic() < deadline:
            sample, resumed = await driving_sample(game, source, previous, point)
            if resumed:
                await steering.stop()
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
            if stage == "门前" and point[1] <= DOORSTEP.point[1] + DOORSTEP_BRAKE_MARGIN + max(.003, speed * .00038):
                break
            if speed > 5.:
                stalled_power = 0.
            elif "w" in ctl.held:
                # Count the command held over the preceding frame, excluding ImpactPause.
                stalled_power += dt
            if stalled_power > 3.2:
                await steering.stop()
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
                attempts = recovery_counts.get(obstacle, 0)
                if obstacle and attempts < (FENCE_RETRIES if obstacle == "fence" else 1):
                    recovery_counts[obstacle] = attempts + 1
                    settled = (await _back_from_fence(game, stage) if obstacle == "fence"
                               else await _back_from_slope_tree(game))
                    if settled is not None:
                        if obstacle == "fence":
                            # Keep the driving budget separate from the two stationary map reads.
                            deadline += min(12., time.monotonic() - now)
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
            coast = _past_fence(stage, point, heading) and impact.coasting(now, kmh, braking="Space" in ctl.held)
            if turn_guard or speed >= desired_speed + (7. if stage == "上坡" else 13.):
                # Brake on a straight wheel, including when the speed cap drops
                # after a lateral deviation. Never hold throttle against the brake.
                keys = {"Space"}
                if turn_guard and now - last_log >= .8:
                    game.ctx.log(f"{stage}大角度偏航 {error:.0f}°，先刹车降速再转向")
            else:
                keys = {steer} if steer else set()
                if not coast and (speed < desired_speed or ("w" in ctl.held and speed < desired_speed + 3.)):
                    keys.add("w")
            keys = await steering.apply(keys, error, speed, sample.captured_at)
            if now - last_log >= .8:
                trace.append({"point": point, "heading": heading, "speed_kmh": kmh, "band": band, "stage": stage,
                              "target_heading": aim, "keys": sorted(keys), "seconds": round(now - started, 2),
                              "steering_limits": steering.limits, "period": round(period, 3),
                              "frame_age": round(now - sample.captured_at, 3)})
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
        try:
            await steering.stop()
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
