"""Follow the ordered in-camp circuit using rolling speed and short steering inputs."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from .routes import (INNER_FORK, PATROL_BRAKE_RELEASE_SEC, PATROL_GAS_TAP, PATROL_TURN_GAS_TAP,
                     Point, RouteLeg, angle_diff_deg, atlas,
                     bearing_deg, distance, is_stalled, segment_progress)
from .vehicle_control import (_brake_to_rest, _on_outgoing_road, patrol_start_taps, pulse_throttle,
                              read_vehicle_pose, relocalize_patrol, safe_abort, vehicle_map_fix)
from .departure import boarding_departure, reverse_and_stop, start_toward_camp
from .south_gate import FORK_APPROACH, FORK_APPROACH_RADIUS, drive_to_camp_gate
from .vision import cruiser_speed_band

ARRIVAL_RADIUS = .030
WATER_ARRIVAL_RADIUS = .036
STUCK_WINDOW = 4
NARROW_MINIMAP_TRAVEL_LIMIT = .22
OPEN_ROAD_MINIMAP_TRAVEL_LIMIT = .32
PATROL_BRAKE_BANDS = ("10-19", "20+")  # The existing meter cannot resolve 15 within the first band.
PATROL_SPEED_CHECK_SEC = .22
FORK_LANE_CORNERS = (atlas(324, 603), atlas(315, 589), atlas(314, 558), atlas(310, 554))
SOUTHWEST_SLOPE_CORNERS = (
    atlas(281, 522), atlas(240, 502),
    atlas(204, 527), atlas(204, 533), atlas(192, 561), atlas(171, 570), atlas(154, 562),
)
# The manual "回到2" recording starts from rest at FORK_APPROACH, facing 356°.
FORK_TURN_INPUTS = (
    (0., "a", True), (.34, "w", True), (.46, "a", False), (.50, "a", True),
    (1.31, "a", False), (1.33, "w", False), (2.10, "a", True), (2.69, "a", False),
    (2.93, "a", True), (4.14, "a", False), (4.79, "s", True), (5.31, "s", False),
    (8.17, "w", True), (8.32, "d", True), (8.66, "d", False), (9.06, "d", True),
    (9.14, "d", False), (9.31, "w", False), (10.92, "s", True), (11.98, "s", False),
)

# The manual 40 -> 41 recording backs up before turning down the west side.
# At 43 the car pauses by the inner court before the last northbound turn.
COURTYARD_REACTION_STOPS = {atlas(305, 279): .90, atlas(334, 396): 0.}


def lane_aim(position, start, end, *, entry_turn=False, outgoing=None, heading=None, lookahead=.025):
    """Aim ahead of the projection on the ordered lane, clamped at its next bend."""
    progress = segment_progress(position, start, end)
    length = distance(start, end)
    if outgoing is not None and heading is not None and not entry_turn:
        next_lane = segment_progress(position, end, outgoing)
        if (.15 < next_lane["t_raw"] < 1 and next_lane["deviation"] < .04
                and next_lane["deviation"] + .004 < distance(position, end)
                and abs(angle_diff_deg(bearing_deg(end, outgoing), heading)) < 55):
            # Rejoin the current direction after drifting wide of the bend.
            next_length = distance(end, outgoing)
            fraction = min(1., next_lane["t_clamped"] + .02 / next_length)
            return tuple(a + fraction * (b - a) for a, b in zip(end, outgoing))
    if outgoing is not None and length and progress["deviation"] <= .015:
        # Carry a short lookahead around the corner instead of turning back
        # to a bend that has already passed beside the car.
        to_bend = (1 - progress["t_clamped"]) * length
        outgoing_length = distance(end, outgoing)
        if to_bend < lookahead and outgoing_length:
            t = min(1., (lookahead - to_bend) / outgoing_length)
            return tuple(a + t * (b - a) for a, b in zip(end, outgoing))
    if not length or progress["deviation"] <= (.006 if entry_turn else .012):
        return end
    ahead = .015 if entry_turn else .025
    projection = progress["t_clamped"]
    t = projection + min(ahead / length, (1. - projection) / 2)
    return tuple(a + t * (b - a) for a, b in zip(start, end))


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
    bridge_events: tuple = ()
    heading: float | None = None
    speed_samples: tuple[tuple[str, int], ...] = ()


async def steer_toward_bearing(game, target_bearing_deg, current_bearing_deg, *, steer_gain=1.0):
    """Steer the moving vehicle with A/D while preserving the camera orientation."""
    if current_bearing_deg is None:
        return 0.
    delta = angle_diff_deg(target_bearing_deg, current_bearing_deg)
    if abs(delta) > 6:
        await game.browser.input.hold("d" if delta > 0 else "a", min(.6, abs(delta)*steer_gain/90))
    return delta


async def _patrol_speed_wait(game, seconds):
    """Interrupt extended driving as soon as the dashboard leaves crawl speed."""
    while seconds >= PATROL_SPEED_CHECK_SEC:
        await asyncio.sleep(PATROL_SPEED_CHECK_SEC)
        seconds -= PATROL_SPEED_CHECK_SEC
        if cruiser_speed_band(reference(await game.frame(fresh=True))) in PATROL_BRAKE_BANDS:
            return False
    await asyncio.sleep(seconds)
    return True


async def _patrol_power(game, key, seconds, *, steer=None):
    """Cut off exceptional sustained inputs, such as a restart on a slope."""
    ctl = game.browser.input
    if steer:
        await ctl.key_down(steer)
    try:
        await ctl.key_down(key)
        try:
            under_limit = await _patrol_speed_wait(game, seconds)
        finally:
            await ctl.key_up(key)
        if not under_limit:
            await ctl.hold("Space", .14)
    finally:
        if steer:
            await ctl.key_up(steer)


async def recover_from_stuck(
    game,
    attempt: int,
    *,
    at_entry: bool = False,
    turn_error: float = 0.,
    reverse_sec: float = .45,
    steer_while_reversing: bool = False,
) -> None:
    """Release throttle, short reverse (`S`), and offset steering to clear rock obstacles."""
    ctl = game.browser.input
    await ctl.release()
    if at_entry:
        reverse_sec = min(reverse_sec, .65 if abs(turn_error) >= 45 else .15)
    steer_key = ("a" if turn_error > 0 else "d") if abs(turn_error) > 10 else ("a" if attempt % 2 else "d")
    # On the southwest incline the measured reverse turn starts steering immediately.
    steer_seconds = reverse_sec if steer_while_reversing else reverse_sec * .4
    await ctl.key_down("s")
    try:
        if await _patrol_speed_wait(game, reverse_sec - steer_seconds):
            await ctl.key_down(steer_key)
            try:
                await _patrol_speed_wait(game, steer_seconds)
            finally:
                await ctl.key_up(steer_key)
    finally:
        await ctl.key_up("s")
    await _brake_to_rest(game, "Space")
    game.ctx.log(f"营内脱困，倒车最多 {reverse_sec:.2f} 秒，方向 {steer_key.upper()}，已执行制动")


async def _creep_through_fork(game, steer):
    """Let a stopped car roll into the tight turn, then catch it with the service brake."""
    ctl = game.browser.input
    try:
        await ctl.key_down(steer)
        await ctl.key_down("Space")
        await ctl.key_down("w")
        await asyncio.sleep(.10)
        await ctl.key_up("Space")
        await asyncio.sleep(PATROL_BRAKE_RELEASE_SEC)
        await ctl.key_down("Space")
        await ctl.key_up("w")
        await asyncio.sleep(.40)
    finally:
        await ctl.release()


async def _replay_fork_turn(game):
    ctl = game.browser.input
    elapsed = 0.
    started = time.monotonic()
    pressed_keys = set()
    try:
        for seconds, key, pressed in FORK_TURN_INPUTS:
            delay = seconds - max(elapsed, time.monotonic() - started)
            if delay > 0 and not await _patrol_speed_wait(game, delay):
                game.ctx.log("门内左转达到限速档，结束固定按键并重新接续路线")
                return
            await (ctl.key_down if pressed else ctl.key_up)(key)
            if pressed:
                pressed_keys.add(key)
            else:
                pressed_keys.discard(key)
            elapsed = seconds
    finally:
        for key in sorted(pressed_keys):
            await ctl.key_up(key)


async def cruise_leg(
    game,
    leg: RouteLeg,
    *,
    max_stuck_retries: int = 3,
    max_pulses_per_waypoint: int = 28,
    pose_reader: Callable[..., Awaitable[tuple[Point | None, float | None, bool]]] | None = None,
    initial_heading: float | None = None,
    outgoing_point: Point | None = None,
    first_waypoint: int = 1,
    start_position: Point | None = None,
    stop_at_end: bool = False,
) -> CruiseResult:
    """Drive one `RouteLeg` using slow pulse-throttle cruising, steering, and stuck recovery."""
    throttle_sec = leg.speed_profile.cruise_throttle_sec
    coast_sec = leg.speed_profile.cruise_coast_sec
    steer_gain = leg.speed_profile.steer_gain
    arrival_radius = WATER_ARRIVAL_RADIUS if leg.terrain == "water_crossing" else ARRIVAL_RADIUS

    current_pos: Point | None = start_position or leg.start
    current_heading = initial_heading
    fork_motion_heading = None
    total_pulses = 0
    stuck_recoveries = 0
    bridge_events = []
    speed_samples: dict[str, int] = {}

    try:
        for wp_idx in range(first_waypoint, len(leg.points)):
            seg_start = leg.points[wp_idx - 1]
            target = leg.points[wp_idx]
            parking = stop_at_end and wp_idx == len(leg.points) - 1
            reaction_stop = leg.terrain == "courtyard" and target in COURTYARD_REACTION_STOPS
            entry_turn = leg.index == 1 and distance(seg_start, INNER_FORK) <= .035
            fork_lane_corner = leg.index == 1 and target in FORK_LANE_CORNERS
            on_southwest_bend = leg.index == 1 and target in SOUTHWEST_SLOPE_CORNERS
            entry_edge = atlas(310, 554)
            entry_lane = leg.index == 1 and target[0] >= entry_edge[0] and target[1] >= entry_edge[1]
            bend_radius = min(arrival_radius, distance(seg_start, target) * .4)
            if target == INNER_FORK or entry_turn or parking:
                bend_radius = min(bend_radius, .010)
            next_point = leg.points[wp_idx + 1] if wp_idx + 1 < len(leg.points) else outgoing_point
            aim_outgoing = next_point if not parking or leg.terrain == "courtyard" else None
            bend = (abs(angle_diff_deg(bearing_deg(target, next_point), bearing_deg(seg_start, target)))
                    if next_point is not None else 0.)
            if bend >= 35 or leg.terrain == "road":
                bend_radius = min(bend_radius, .013)
            if parking and target != INNER_FORK:
                # Brake on approach; the survey checks the settled world-map pose.
                bend_radius = min(.025, distance(seg_start, target) * .6)
            recent_positions: list[Point] = []
            stalled_after_gas = False
            reverse_attempts = 0
            reverse_origin = None
            waypoint_recoveries = 0
            recovered_heading = None
            bridge = (leg.index == 7 and 2 <= wp_idx <= 5) or (leg.index == 9 and wp_idx <= 4)
            bridge_exit = (leg.index, wp_idx) in ((7, 5), (9, 4))
            southeast_approach = leg.index == 8 and wp_idx >= 2
            lookahead = .043 if on_southwest_bend else (.034 if southeast_approach else .025)
            narrow_approach = southeast_approach or (leg.index == 9 and wp_idx >= 11)
            travel_limit = (NARROW_MINIMAP_TRAVEL_LIMIT if bridge or narrow_approach or leg.terrain != "road"
                            else OPEN_ROAD_MINIMAP_TRAVEL_LIMIT)
            if bridge or narrow_approach:
                bend_radius = min(bend_radius, .009)
            north_descent = seg_start[0] > target[0] >= atlas(297, 154)[0] and target[1] < .21
            west_descent = atlas(164, 172)[1] <= seg_start[1] < target[1] <= atlas(126, 287)[1]
            downhill = leg.index == 5 and (north_descent or west_descent)
            consecutive_misses = 0
            # The recorded 5 -> 6 turn starts with rolling power and several D taps.
            barracks_launch = leg.index == 1 and seg_start == atlas(171, 570)

            best_remaining = distance(current_pos or seg_start, target)
            remaining_attempts = max_pulses_per_waypoint
            while remaining_attempts > 0:
                if pose_reader is None:
                    last_map_recovery = getattr(game, "patrol_last_map_recovery", None)
                    can_relocalize = (last_map_recovery is None or current_pos is None
                                      or distance(last_map_recovery, current_pos) >= .015)
                    pos, heading, in_vehicle = await read_vehicle_pose(game, last_position=current_pos,
                                                                       map_fallback=consecutive_misses >= 5 and can_relocalize,
                                                                       patrol=True, minimap_travel_limit=travel_limit)
                    if not in_vehicle:
                        # Map transitions and intermittent missing dashboard
                        # digits also occur while following an interior lane.
                        for _ in range(6):
                            await asyncio.sleep(.2)
                            pos, heading, in_vehicle = await read_vehicle_pose(
                                game, last_position=current_pos, patrol=True, minimap_travel_limit=travel_limit)
                            if in_vehicle:
                                break
                    if heading is None and pos is not None and current_heading is None:
                        pos = None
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

                # Slow down even if this frame finishes a waypoint or loses the map fix.
                speed = getattr(game, "gate_speed_band", "unknown")
                if speed == "20+" or (pos is None and speed in PATROL_BRAKE_BANDS):
                    await game.browser.input.hold("Space", .22 if speed == "20+" else .10)

                if pos is not None:
                    remaining_attempts -= 1
                    consecutive_misses = 0
                    prev_pos = current_pos
                    current_pos = pos
                    after_reverse = reverse_origin is not None
                    if after_reverse:
                        dx, dy = (p - b for p, b in zip(pos, reverse_origin))
                        game.ctx.log(f"巡场 {leg.index} 段折点 {wp_idx} 倒车后，车位 {pos[0]:.3f},{pos[1]:.3f}，"
                                     f"位移 {dx:+.3f},{dy:+.3f}")
                        if fork_lane_corner and distance(pos, reverse_origin) >= .008:
                            # A real retreat needs one forward attempt from its new position.
                            waypoint_recoveries = min(waypoint_recoveries, max_stuck_retries - 1)
                        reverse_origin = None
                    if heading is not None:
                        current_heading = heading
                    elif prev_pos is not None and distance(prev_pos, pos) >= 0.004:
                        current_heading = bearing_deg(prev_pos, pos)
                    exit_heading = current_heading
                    if fork_lane_corner:
                        # A rolling car can enter the adjacent lane before its nose aligns with it.
                        if after_reverse:
                            fork_motion_heading = None
                        elif prev_pos is not None and .004 <= distance(prev_pos, pos) < .075:
                            fork_motion_heading = bearing_deg(prev_pos, pos)
                        elif getattr(game, "gate_speed_band", None) == "zero":
                            fork_motion_heading = None
                        if fork_motion_heading is not None:
                            exit_heading = fork_motion_heading

                    exit_width = min(bend_radius, arrival_radius * .70)
                    if distance(current_pos, target) <= bend_radius:
                        break
                    # A rolling car can pass a waypoint between two minimap frames.
                    # Advance only when the measured travel segment crossed its radius.
                    if prev_pos is not None and .003 < distance(prev_pos, pos) < .075:
                        crossed = segment_progress(target, prev_pos, pos)
                        if 0 < crossed["t_raw"] < 1 and crossed["deviation"] <= bend_radius:
                            break
                    proj = segment_progress(current_pos, seg_start, target)
                    if proj["remaining"] < best_remaining - .005:
                        best_remaining = proj["remaining"]
                        remaining_attempts = max_pulses_per_waypoint
                        waypoint_recoveries = 0
                        stalled_after_gas = False
                    if (not parking or bridge_exit) and next_point is not None:
                        outgoing_heading = bearing_deg(target, next_point)
                        if (fork_lane_corner and exit_heading is not None
                                and abs(angle_diff_deg(outgoing_heading, exit_heading)) < 70):
                            fork_exit_width = .012 if distance(target, next_point) <= .014 else .020
                            exit_width = max(exit_width, fork_exit_width)
                        if (leg.terrain == "road" and (not bridge or bridge_exit) and not narrow_approach
                                and not entry_turn and not entry_lane and bend < 65
                                and current_heading is not None
                                and abs(angle_diff_deg(outgoing_heading, current_heading)) < (50 if bend < 35 else 35)):
                            # Once aligned with the next section, follow its lane
                            # instead of looping back around a nearby atlas vertex.
                            exit_width = max(exit_width, .019 if bend < 35 else .015)
                        if _on_outgoing_road(current_pos, target, next_point, exit_width):
                            break
                    if (leg.terrain == "road" and not bridge and not narrow_approach and not parking
                            and (fork_lane_corner or not (entry_turn or entry_lane))
                            and next_point is not None and bend < 65 and exit_heading is not None):
                        # A fresh fix can land several short vertices ahead after coasting downhill.
                        connected = False
                        previous_bearing = bearing_deg(target, next_point)
                        past_outgoing = segment_progress(current_pos, target, next_point)["t_raw"] >= 1.
                        bend_limit = 55 if past_outgoing else 35
                        heading_limit = 70 if past_outgoing or fork_lane_corner else 45
                        connected_width = .020 if fork_lane_corner else (.014 if past_outgoing else .016)
                        for a, b in zip(leg.points[wp_idx + 1:wp_idx + 3], leg.points[wp_idx + 2:wp_idx + 4]):
                            bearing = bearing_deg(a, b)
                            if distance(target, b) > .10 or abs(angle_diff_deg(bearing, previous_bearing)) >= bend_limit:
                                break
                            if (abs(angle_diff_deg(bearing, exit_heading)) < heading_limit
                                    and _on_outgoing_road(current_pos, a, b, connected_width)):
                                connected = True
                                break
                            previous_bearing = bearing
                        if connected:
                            break

                    recent_positions.append(current_pos)
                    if len(recent_positions) > STUCK_WINDOW:
                        recent_positions.pop(0)
                    if recovered_heading is not None and current_heading is not None:
                        previous_error = abs(angle_diff_deg(bearing_deg(current_pos, target), recovered_heading))
                        current_error = abs(angle_diff_deg(bearing_deg(current_pos, target), current_heading))
                        if previous_error - current_error >= 30:
                            waypoint_recoveries = min(waypoint_recoveries, max_stuck_retries - 1)
                            recent_positions.clear()
                            recovered_heading = None
                    tolerance = .004 if getattr(game, "gate_speed_band", None) == "zero" else .0025
                    if (speed not in PATROL_BRAKE_BANDS and len(recent_positions) == STUCK_WINDOW
                            and is_stalled(recent_positions, min_displacement=tolerance)):
                        if waypoint_recoveries >= max_stuck_retries:
                            await safe_abort(
                                game,
                                "overworld_v2_route_blocked",
                                f"路段 {leg.from_name}->{leg.to_name} 补油和修正后仍未取得位移，已停车",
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
                        waypoint_recoveries += 1
                        recent_positions.clear()
                        aim = lane_aim(current_pos, seg_start, target, entry_turn=entry_turn,
                                       outgoing=aim_outgoing,
                                       heading=current_heading if leg.terrain == "road" and not (bridge or narrow_approach) else None,
                                       lookahead=lookahead)
                        error = angle_diff_deg(bearing_deg(current_pos, aim), current_heading) if current_heading is not None else 0.
                        steering = ("d" if error > 0 else "a") if abs(error) > 8 else None
                        stalled_speed = getattr(game, "gate_speed_band", None)
                        if stalled_speed in ("zero", "1-9"):
                            at_entry = leg.index == 1 and wp_idx == 1
                            can_reverse = leg.terrain != "water_crossing" and not bridge
                            retry_reverse = reverse_attempts == 1 and not (at_entry or on_southwest_bend)
                            if can_reverse and ((stalled_after_gas and reverse_attempts == 0) or retry_reverse):
                                longer_reverse = retry_reverse or (on_southwest_bend and abs(error) >= 40)
                                fork_turn = at_entry and abs(error) >= 45
                                reverse_seconds = 1.8 if longer_reverse else .45
                                if fork_turn:
                                    reverse_seconds = .65
                                if stalled_speed == "1-9":
                                    await _brake_to_rest(game, "Space")
                                reverse_origin = current_pos
                                await recover_from_stuck(
                                    game, stuck_recoveries, at_entry=at_entry, turn_error=error,
                                    reverse_sec=reverse_seconds,
                                    steer_while_reversing=longer_reverse or fork_turn,
                                )
                                if longer_reverse:
                                    recovered_heading = current_heading
                                reverse_attempts += 1
                                stalled_after_gas = False
                            else:
                                near_parking = parking and distance(current_pos, target) < bend_radius * 1.5
                                if bridge and stalled_after_gas and reverse_attempts == 0 and abs(error) >= 15:
                                    await _brake_to_rest(game, "Space")
                                    await _patrol_power(game, "s", 1.45)
                                    await _brake_to_rest(game, "Space")
                                    reverse_attempts += 1
                                    game.ctx.log("桥面驶离护栏，沿当前车轴短退后重新对线")
                                elif bridge:
                                    # The east approach needs a single push over the deck lip.
                                    ramp = (leg.index, wp_idx) == (9, 1)
                                    gas = .85 if ramp else .55
                                    await _patrol_power(game, "w", gas, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log(f"桥面车位停滞，补油 {gas:.2f} 秒回正")
                                elif narrow_approach and abs(error) > 30:
                                    await pulse_throttle(game, .42, coast_sec, steer_key=steering, steer_seconds=.42)
                                elif fork_lane_corner or (at_entry and (entry_turn or abs(error) >= 45)):
                                    gas = .64 if abs(error) >= 45 else .54
                                    await _patrol_power(game, "w", gas, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log("第一岔口给油转向，确认左支的起步位移")
                                elif (leg.terrain == "road" and not (downhill or entry_lane or entry_turn or near_parking)
                                      or leg.terrain == "courtyard" and not near_parking and abs(error) <= 30):
                                    # Four separate starts lose momentum on the camp inclines.
                                    gas = .68 if abs(error) >= 45 or steering is None else .42
                                    await _patrol_power(game, "w", gas, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log(f"巡场零速且车位未动，补油最多 {gas:.2f} 秒后复测")
                                else:
                                    await patrol_start_taps(game.browser.input, steering, count=2, seconds=.20)
                                    game.ctx.log("巡场零速且车位未动，短点油补坡")
                                stalled_after_gas = True
                        else:
                            await pulse_throttle(game, PATROL_TURN_GAS_TAP if steering else PATROL_GAS_TAP,
                                                 coast_sec, steer_key=steering, steer_seconds=.24)
                        continue
                else:
                    consecutive_misses += 1
                    if consecutive_misses >= 6:
                        if pose_reader is None:
                            await _brake_to_rest(game, "Space")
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
                    continue

                anchor = current_pos or seg_start
                aim = lane_aim(anchor, seg_start, target, entry_turn=entry_turn,
                               outgoing=aim_outgoing,
                               heading=current_heading if leg.terrain == "road" and not (bridge or narrow_approach) else None,
                               lookahead=lookahead)
                target_bearing = bearing_deg(anchor, aim)
                if current_heading is None:
                    await safe_abort(game, "overworld_v2_vehicle_heading_unknown", "未确认警车车头朝向", leg=leg)
                delta = angle_diff_deg(target_bearing, current_heading)
                deadband = 4 if bridge or narrow_approach else (18 if leg.terrain == "water_crossing" else 8)
                steer_key = ("d" if delta > 0 else "a") if abs(delta) > deadband else None
                speed_samples[speed] = speed_samples.get(speed, 0) + 1
                if (entry_turn and target == FORK_LANE_CORNERS[0] and total_pulses == 0 and speed == "zero"
                        and distance(anchor, FORK_APPROACH) <= FORK_APPROACH_RADIUS
                        and abs(angle_diff_deg(current_heading, 356.)) <= 8):
                    game.ctx.log("从实测停车位复现左转，驶入左支后核对位置")
                    await _replay_fork_turn(game)
                    if pose_reader is None:
                        await _brake_to_rest(game, "Space")
                        current_pos, current_heading = await relocalize_patrol(game, parked=True)
                    total_pulses += 1
                    continue
                step = distance(recent_positions[-1], recent_positions[-2]) if len(recent_positions) >= 2 else 0.
                until_target = distance(anchor, target)
                near_bend = until_target <= arrival_radius + 2 * step and bend >= 35
                near_stop = (target == INNER_FORK and until_target < .06) or (
                    (parking or reaction_stop) and until_target < bend_radius + max(.012, 2 * step)
                )
                rolling_without_meter = entry_lane and speed == "unknown" and step >= .005
                sharp_fork_turn = fork_lane_corner and not entry_turn and abs(delta) >= 55
                turn_time = min(.50, abs(delta)*steer_gain/100)
                if abs(delta) > 60 and not bridge and leg.terrain != "water_crossing" and speed in ("zero", "1-9"):
                    turn_time = min(1.15, abs(delta)/95)
                if ((on_southwest_bend or sharp_fork_turn) and abs(delta) >= 85 and speed in ("zero", "1-9")
                        and reverse_attempts == 0 and segment_progress(anchor, seg_start, target)["deviation"] > .020):
                    if speed == "1-9":
                        await _brake_to_rest(game, "Space")
                    reverse_origin = anchor
                    await recover_from_stuck(game, stuck_recoveries + 1, turn_error=delta,
                                             reverse_sec=.85, steer_while_reversing=True)
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                elif sharp_fork_turn and speed == "zero":
                    await _creep_through_fork(game, steer_key)
                elif fork_lane_corner and not entry_turn and speed == "zero" and abs(delta) < 45:
                    await _patrol_power(game, "w", .62, steer=steer_key)
                    await asyncio.sleep(coast_sec)
                elif entry_turn and wp_idx == 1 and speed == "zero" and abs(delta) < 45:
                    await _patrol_power(game, "w", .48, steer=steer_key)
                    await asyncio.sleep(coast_sec)
                elif ((entry_turn or fork_lane_corner) and abs(delta) >= 45
                        and (speed == "zero" or speed == "1-9" and not sharp_fork_turn)):
                    gas = .44 if speed == "zero" else .26
                    await pulse_throttle(game, gas, coast_sec, steer_key=steer_key, steer_seconds=gas)
                elif speed in PATROL_BRAKE_BANDS or rolling_without_meter or (sharp_fork_turn and speed == "1-9"):
                    brake_seconds = (.40 if sharp_fork_turn else .16 if entry_lane and steer_key else
                                     .14 if near_bend or bridge or downhill or abs(delta) >= 35 else .10)
                    # Reduce speed as the wheels turn. Delaying the steering until
                    # after the brake leaves the car sliding past the entry bend.
                    ctl = game.browser.input
                    if steer_key:
                        await ctl.key_down(steer_key)
                    try:
                        if speed != "20+":  # Already braked before advancing the waypoint.
                            await ctl.hold("Space", brake_seconds)
                        if steer_key:
                            await asyncio.sleep(max(0., turn_time - brake_seconds))
                    finally:
                        if steer_key:
                            await ctl.key_up(steer_key)
                    await asyncio.sleep(coast_sec)
                elif speed == "zero":
                    if (barracks_launch and steer_key == "d" and distance(anchor, seg_start) < .015
                            and abs(angle_diff_deg(current_heading, 260.)) <= 12):
                        barracks_launch = False
                        await pulse_throttle(game, .42, coast_sec, steer_key="d", steer_seconds=.42)
                        game.ctx.log("驶出 5 号点，短点油右转后复测车位")
                        total_pulses += 1
                        continue
                    if on_southwest_bend and not near_stop and abs(delta) < 85:
                        await pulse_throttle(game, .42, coast_sec, steer_key=steer_key, steer_seconds=turn_time)
                    else:
                        await patrol_start_taps(game.browser.input, steer_key, count=2)
                        await asyncio.sleep(coast_sec)
                elif (downhill or entry_lane) and speed == "1-9":
                    if steer_key:
                        await game.browser.input.hold(steer_key, turn_time)
                    await asyncio.sleep(coast_sec)
                else:
                    gas = min(throttle_sec, PATROL_TURN_GAS_TAP if steer_key else PATROL_GAS_TAP)
                    if on_southwest_bend and speed == "1-9" and 45 <= abs(delta) < 85:
                        gas = min(throttle_sec, .14)
                    if steer_key and turn_time > gas:
                        ctl = game.browser.input
                        await ctl.key_down(steer_key)
                        try:
                            await pulse_throttle(game, gas, 0)
                            await asyncio.sleep(turn_time - gas)
                        finally:
                            await ctl.key_up(steer_key)
                        await asyncio.sleep(coast_sec)
                    else:
                        await pulse_throttle(game, gas, coast_sec, steer_key=steer_key,
                                             steer_seconds=turn_time)
                total_pulses += 1
                if total_pulses % 6 == 1:
                    game.ctx.log(f"巡场 {leg.index} 段折点 {wp_idx}，车位 {anchor[0]:.3f},{anchor[1]:.3f}，"
                                 f"折点坐标 {target[0]:.3f},{target[1]:.3f}，"
                                 f"车头 {current_heading:.0f}°，目标 {target_bearing:.0f}°，"
                                 f"方向 {(steer_key or '—').upper()}，仪表 {speed}")
            else:
                if current_pos is None or distance(current_pos, target) > bend_radius:
                    if pose_reader is None:
                        await _brake_to_rest(game, "Space")
                    await safe_abort(
                        game,
                        "overworld_v2_waypoint_timeout",
                        f"路段 {leg.from_name}->{leg.to_name} 持续未能靠近折点 {wp_idx}",
                        evidence_label="overworld_v2_timeout",
                        leg=leg,
                        waypoint_index=wp_idx,
                        position=current_pos,
                        state={"target": list(target), "pulses": total_pulses},
                    )
            if leg.index == 1 and target == INNER_FORK and pose_reader is None:
                await _brake_to_rest(game, "Space")
                game.ctx.log("门内第一岔口停稳，从左支重新起步")
            if reaction_stop:
                await _brake_to_rest(game, "Space")
                reverse = COURTYARD_REACTION_STOPS[target]
                if reverse:
                    await _patrol_power(game, "s", reverse, steer="d")
                    await _brake_to_rest(game, "Space")
                await asyncio.sleep(2.5)
                game.ctx.log("中央营房弯道已停留 2.5 秒，继续巡场")
            marker = {(7, 2): "东北斜桥入口", (7, 5): "东北斜桥驶出",
                      (9, 1): "东南桥东端入口", (9, 4): "东南桥西端驶出"}.get((leg.index, wp_idx))
            if marker:
                bridge_events.append({"name": marker, "point": current_pos, "time": time.time()})
                game.ctx.log(marker)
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
        bridge_events=tuple(bridge_events),
        heading=current_heading,
        speed_samples=tuple(speed_samples.items()),
    )


async def cruise_route(
    game,
    legs: list[RouteLeg],
    *,
    max_stuck_retries: int = 3,
    on_leg_done: Callable[[CruiseResult], Awaitable[None]] | None = None,
    pose_reader: Callable[..., Awaitable[tuple[Point | None, float | None, bool]]] | None = None,
    initial_heading: float | None = None,
    first_waypoint: int = 1,
    start_position: Point | None = None,
) -> list[CruiseResult]:
    """Execute all patrol legs sequentially with per-leg checkpoint callbacks."""
    results: list[CruiseResult] = []
    for idx, leg in enumerate(legs):
        outgoing = legs[idx + 1].points[1] if idx + 1 < len(legs) else None
        # Through turns keep rolling across the photo checkpoint. Near-right-angle
        # transitions to narrow lanes still settle before starting the next leg.
        sharp_handoff = outgoing is not None and abs(angle_diff_deg(
            bearing_deg(leg.end, outgoing), bearing_deg(leg.points[-2], leg.end)
        )) >= 90
        result = await cruise_leg(
            game,
            leg,
            max_stuck_retries=max_stuck_retries,
            pose_reader=pose_reader,
            initial_heading=initial_heading if not results else results[-1].heading,
            first_waypoint=first_waypoint if idx == 0 else 1,
            start_position=start_position if idx == 0 else results[-1].position,
            stop_at_end=outgoing is None or sharp_handoff,
            outgoing_point=outgoing,
        )
        results.append(result)
        if sharp_handoff and pose_reader is None and leg.end not in COURTYARD_REACTION_STOPS:
            await _brake_to_rest(game, "Space")
            if getattr(game, "patrol_odometry_distance", 0.) >= NARROW_MINIMAP_TRAVEL_LIMIT:
                position, heading = await relocalize_patrol(game, parked=True)
                result = replace(result, position=position, heading=heading)
                results[-1] = result
        if on_leg_done is not None:
            await on_leg_done(result)
    return results
