"""Follow the ordered in-camp circuit using rolling speed and short steering inputs."""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from cloud_nte.game.modules.overworld.overworld_navigation import reference

from .routes import (
    BRIDGE_EXITS,
    BRIDGE_MARKERS,
    BRIDGE_POINTS,
    CENTRAL_SOUTH_TURN,
    COURTYARD_EASTBOUND_TURN,
    COURTYARD_NORTHBOUND_ENTRY,
    COURTYARD_NORTHEAST_APPROACH,
    COURTYARD_PARK,
    COURTYARD_RAMP,
    COURTYARD_RAMP_FOOT,
    COURTYARD_RAMP_SLOPE,
    EAST_BANK_BRIDGE_TURN,
    INNER_FORK,
    NARROW_ROAD_POINTS,
    NORTH_CONNECTOR_TURN,
    NORTHEAST_BRIDGE_APPROACH,
    NORTHEAST_BRIDGE_DECK,
    NORTHEAST_BRIDGE_ENTRY,
    NORTHEAST_BRIDGE_EXIT,
    NORTHEAST_INNER_BANK_TURN,
    PATROL_BRAKE_RELEASE_SEC,
    PATROL_GAS_TAP,
    PATROL_TURN_GAS_TAP,
    SHALLOW_WATER_EXIT,
    SOUTHEAST_APPROACH,
    SOUTHEAST_BRIDGE_APPROACH,
    SOUTHEAST_BRIDGE_DECK,
    SOUTHEAST_BRIDGE_ENTRY,
    SOUTHEAST_BRIDGE_EXIT,
    WEST_CONNECTOR,
    Point,
    RouteLeg,
    angle_diff_deg,
    atlas,
    bearing_deg,
    distance,
    is_stalled,
    segment_progress,
    shallow_bank_recovery,
)
from .south_gate import FORK_APPROACH, FORK_APPROACH_RADIUS
from .vehicle_control import (
    _brake_to_rest,
    _on_outgoing_road,
    patrol_start_taps,
    pulse_throttle,
    read_vehicle_pose,
    reanchor_patrol_checkpoint,
    relocalize_patrol,
    remember_patrol_checkpoint,
    safe_abort,
)
from .vision import cruiser_speed_band, patrol_speed_kmh

ARRIVAL_RADIUS = .030
WATER_ARRIVAL_RADIUS = .036
STUCK_WINDOW = 4
ROLLING_STUCK_WINDOW = 7
NARROW_MINIMAP_TRAVEL_LIMIT = .22
OPEN_ROAD_MINIMAP_TRAVEL_LIMIT = .32
PATROL_BRAKE_BANDS = ("10-19", "20+")  # Narrow passages keep the lower speed cap.
PATROL_ROAD_MIN_KMH = 5
PATROL_ROAD_MAX_KMH = 15
PATROL_ENEMY_STOP_SECONDS = 4.
PATROL_SPEED_CHECK_SEC = .16
ROLLING_COAST_LIMIT = .12
STRAIGHT_FIX_GRACE_SECONDS = 2.2
ROAD_EDGE = .020
ROAD_REJOIN_LIMIT = .038
MAX_ROAD_DEVIATION = .055
WEST_CRAWL_LEGS = {1, 2, 3}
WEST_CRAWL_WIDTH = .042
WEST_CRAWL_LIMIT = .070
WEST_BARREL_CORNER = atlas(205, 418)
NORTH_CONNECTOR_ENTRY = atlas(286, 213)
CENTRAL_SOUTH_CRATE_CURVE = {atlas(392, 495), atlas(378, 502)}
CENTRAL_SOUTH_ENTRY = atlas(329, 510)
BRIDGE_LANE = .0075
SOUTHEAST_BRIDGE_LEFT_CLEARANCE = .0035
PATROL_MAP_CHECK_INTERVAL = 15.
FORK_LANE_CORNERS = (atlas(324, 603), atlas(315, 589), atlas(314, 558), atlas(310, 554))
WEST_TURN_START = atlas(302, 539)
WEST_ENTRY_LANE = {WEST_TURN_START, atlas(281, 521), atlas(255, 510), atlas(230, 497)}
# The manual "回到2" recording starts from rest at FORK_APPROACH, facing 356°.
FORK_TURN_INPUTS = (
    (0., "a", True), (.34, "w", True), (.46, "a", False), (.50, "a", True),
    (1.31, "a", False), (1.33, "w", False), (2.10, "a", True), (2.69, "a", False),
    (2.93, "a", True), (4.14, "a", False), (4.79, "s", True), (5.31, "s", False),
    (8.17, "w", True), (8.32, "d", True), (8.66, "d", False), (9.06, "d", True),
    (9.14, "d", False), (9.31, "w", False), (10.92, "s", True), (11.98, "s", False),
)

# Space marked beyond each corner can be used when the rear points into it.
COURTYARD_TURN_SPACE = {atlas(416, 303): atlas(478, 323), atlas(305, 279): atlas(312, 259)}
COURTYARD_SETTLE_STOPS = {atlas(305, 279), COURTYARD_RAMP}


def at_calibrated_fork_start(position, heading):
    return (heading is not None and distance(position, FORK_APPROACH) <= FORK_APPROACH_RADIUS
            and abs(angle_diff_deg(heading, 356.)) <= 10.)


def lane_aim(position, start, end, *, entry_turn=False, outgoing=None, heading=None,
             lookahead=.025, centerline_tolerance=.012):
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
    if outgoing is not None and length:
        # Carry a short lookahead around the corner instead of turning back
        # to a bend that has already passed beside the car.
        gentle_bend = (not entry_turn and heading is not None
                       and abs(angle_diff_deg(bearing_deg(end, outgoing), bearing_deg(start, end))) < 35.)
        rejoining = gentle_bend and .015 < progress["deviation"] <= .030
        horizon = max(lookahead, .045) if rejoining else lookahead
        to_bend = (1 - progress["t_clamped"]) * length
        outgoing_length = distance(end, outgoing)
        corner_tolerance = centerline_tolerance + .003
        if (progress["deviation"] <= corner_tolerance or rejoining) and to_bend < horizon and outgoing_length:
            t = min(1., (horizon - to_bend) / outgoing_length)
            return tuple(a + t * (b - a) for a, b in zip(end, outgoing))
    if not length or progress["deviation"] <= (.006 if entry_turn else centerline_tolerance):
        return end
    ahead = .015 if entry_turn else max(lookahead, min(.040, progress["deviation"]))
    projection = progress["t_clamped"]
    t = projection + min(ahead / length, (1. - projection) / 2)
    return tuple(a + t * (b - a) for a, b in zip(start, end))


def west_bypass_aim(position, start, end, bend, attempt):
    """Pick a low-speed detour to the other side of the current road line."""
    progress = segment_progress(position, start, end)
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = distance(start, end)
    if not length:
        return end
    nx, ny = -dy / length, dx / length
    closest = progress["closest"]
    offset = (position[0] - closest[0]) * nx + (position[1] - closest[1]) * ny
    side = -1 if offset > 0 else 1
    if attempt == 2:
        side = -side
    fraction = min(1., progress["t_clamped"] + .034 / length)
    width = .012 if bend else .019
    return (start[0] + dx * fraction + nx * width * side,
            start[1] + dy * fraction + ny * width * side)


def _can_follow_west_branch(position, heading, corner, onward):
    return (heading is not None and onward is not None
            and _on_outgoing_road(position, corner, onward, WEST_CRAWL_WIDTH)
            and abs(angle_diff_deg(bearing_deg(position, onward), heading)) <= 50.)


def _bridge_line(position, heading, start, end):
    """Measure the line the cruiser would follow with its steering released."""
    length = distance(start, end)
    dx, dy = ((b - a) / length for a, b in zip(start, end))
    x, y = (a - b for a, b in zip(position, start))
    along = x * dx + y * dy
    lateral = -x * dy + y * dx
    yaw_error = angle_diff_deg(heading, bearing_deg(start, end))
    exit_offset = lateral + max(0., length - along) * math.tan(math.radians(yaw_error))
    return along, lateral, yaw_error, exit_offset


def courtyard_backing_steer(position, heading, incoming, corner, outgoing):
    if (heading is None or outgoing is None or position is None
            or distance(position, corner) > .025):
        return None
    error = angle_diff_deg(bearing_deg(corner, outgoing), heading)
    if abs(error) < 40.:
        return None
    rear = heading + 180.
    if any(distance(position, space) > .015 and abs(angle_diff_deg(bearing_deg(position, space), rear)) <= 35.
           for space in (COURTYARD_TURN_SPACE[corner], incoming)):
        return "a" if error > 0 else "d"
    return None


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


async def _patrol_speed_wait(game, seconds, *, brake_bands=PATROL_BRAKE_BANDS, speed_samples=None, road_speed=False):
    """Interrupt extended driving as soon as the dashboard leaves crawl speed."""
    try:
        # Capturing the speedometer is part of the holding time.
        async with asyncio.timeout(seconds):
            while seconds >= PATROL_SPEED_CHECK_SEC:
                await asyncio.sleep(PATROL_SPEED_CHECK_SEC)
                seconds -= PATROL_SPEED_CHECK_SEC
                pixels = reference(await game.frame(fresh=True))
                speed = cruiser_speed_band(pixels)
                if speed_samples is not None:
                    speed_samples[speed] = speed_samples.get(speed, 0) + 1
                if speed not in brake_bands:
                    continue
                kmh = patrol_speed_kmh(pixels, speed)
                if kmh is not None and (speed == "1-9" and kmh < PATROL_ROAD_MIN_KMH
                                        or road_speed and speed == "10-19" and kmh <= PATROL_ROAD_MAX_KMH):
                    continue
                game.gate_speed_band = speed
                return False
            await asyncio.sleep(seconds)
    except TimeoutError:
        pass
    return True


async def _patrol_power(game, key, seconds, *, steer=None, steer_seconds=None, brake_bands=PATROL_BRAKE_BANDS,
                        road_speed=False):
    """Cut off exceptional sustained inputs, such as a restart on a slope."""
    ctl = game.browser.input
    game.last_parked_world_map = None
    start_crawl = not road_speed and key == "w" and seconds <= .68 and getattr(game, "gate_speed_band", None) == "zero"
    release_bands = ("1-9", *brake_bands) if start_crawl else brake_bands
    if steer:
        await ctl.key_down(steer)
    try:
        await ctl.key_down(key)
        try:
            if steer and steer_seconds is not None and steer_seconds < seconds:
                under_limit = await _patrol_speed_wait(game, steer_seconds, brake_bands=release_bands, road_speed=road_speed)
                await ctl.key_up(steer)
                steer = None
                if under_limit:
                    under_limit = await _patrol_speed_wait(game, seconds - steer_seconds, brake_bands=release_bands,
                                                           road_speed=road_speed)
            else:
                under_limit = await _patrol_speed_wait(game, seconds, brake_bands=release_bands, road_speed=road_speed)
        finally:
            await ctl.key_up(key)
        if not under_limit and getattr(game, "gate_speed_band", None) in brake_bands:
            soft_brake = road_speed and game.gate_speed_band == "10-19"
            await ctl.hold("ShiftLeft" if soft_brake else "Space", .12 if soft_brake else .14)
    finally:
        if steer:
            await ctl.key_up(steer)


async def _roll_straight(game, throttle, coast, *, speed_samples=None, road_speed=False):
    """Hold W across an aligned stretch and read only the speedometer until the next fix."""
    ctl = game.browser.input
    game.last_parked_world_map = None
    await ctl.key_down("w")
    try:
        under_limit = await _patrol_speed_wait(game, min(.95, 3 * throttle), speed_samples=speed_samples,
                                               road_speed=road_speed)
    finally:
        await ctl.key_up("w")
    if not under_limit:
        soft_brake = road_speed and game.gate_speed_band == "10-19"
        await ctl.hold("ShiftLeft" if soft_brake else "Space", .22 if game.gate_speed_band == "20+" else .10)
    elif coast:
        await asyncio.sleep(min(.05, coast))
    return 1


async def _pause_for_enemy_bar(game):
    if getattr(game, "patrol_enemy_streak", 0) < 2 or getattr(game, "patrol_enemy_handled", False):
        return False
    await game.browser.input.release()
    await _brake_to_rest(game, "Space")
    game.patrol_enemy_handled = True
    game.ctx.log("巡场识别到敌人血条，已停稳并等待 4 秒")
    await asyncio.sleep(PATROL_ENEMY_STOP_SECONDS)
    return True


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
    game.last_parked_world_map = None
    if at_entry:
        reverse_sec = min(reverse_sec, .65 if abs(turn_error) >= 45 else .15)
    steer_key = ("a" if turn_error > 0 else "d") if abs(turn_error) > 10 else None
    steer_seconds = reverse_sec if steer_while_reversing else reverse_sec * .4
    await ctl.key_down("s")
    try:
        if steer_key is None:
            await _patrol_speed_wait(game, reverse_sec)
        elif await _patrol_speed_wait(game, reverse_sec - steer_seconds):
            await ctl.key_down(steer_key)
            try:
                await _patrol_speed_wait(game, steer_seconds)
            finally:
                await ctl.key_up(steer_key)
    finally:
        await ctl.key_up("s")
    await _brake_to_rest(game, "Space")
    game.ctx.log(f"营内脱困，倒车最多 {reverse_sec:.2f} 秒，方向 {steer_key.upper() if steer_key else '直退'}，已执行制动")


async def _creep_through_fork(game, steer):
    """Let a stopped car roll into the tight turn, then catch it with the service brake."""
    ctl = game.browser.input
    game.last_parked_world_map = None
    try:
        await ctl.key_down(steer)
        await ctl.key_down("Space")
        await ctl.key_down("w")
        await asyncio.sleep(.10)
        await ctl.key_up("Space")
        await _patrol_speed_wait(game, PATROL_BRAKE_RELEASE_SEC)
        await ctl.key_down("Space")
        await ctl.key_up("w")
        await asyncio.sleep(.40)
    finally:
        await ctl.release()


async def _replay_fork_turn(game):
    ctl = game.browser.input
    game.last_parked_world_map = None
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
    bridge_heading = None
    bridge_approach_verified = False
    bridge_motion_verified = False
    bridge_retreats = 0
    bridge_previous_retreat = None

    try:
        for wp_idx in range(first_waypoint, len(leg.points)):
            seg_start = leg.points[wp_idx - 1]
            target = leg.points[wp_idx]
            parking = stop_at_end and wp_idx == len(leg.points) - 1
            settle_stop = leg.terrain == "courtyard" and target in COURTYARD_SETTLE_STOPS
            entry_turn = leg.index == 1 and distance(seg_start, INNER_FORK) <= .035
            fork_lane_corner = leg.index == 1 and target in FORK_LANE_CORNERS
            entry_edge = atlas(310, 554)
            entry_lane = leg.index == 1 and target[0] >= entry_edge[0] and target[1] >= entry_edge[1]
            bend_radius = min(arrival_radius, distance(seg_start, target) * .4)
            if target == INNER_FORK or entry_turn or parking:
                bend_radius = min(bend_radius, .010)
            next_point = leg.points[wp_idx + 1] if wp_idx + 1 < len(leg.points) else outgoing_point
            west_recovery = (leg.terrain == "road" and leg.index in WEST_CRAWL_LEGS and not entry_turn
                             and target != INNER_FORK
                             and not (leg.index == 3 and wp_idx == len(leg.points) - 1))
            relaxed_west = west_recovery and not fork_lane_corner and (not parking or next_point is not None)
            inner_bank_turn = target == NORTHEAST_INNER_BANK_TURN and next_point == NORTHEAST_BRIDGE_APPROACH
            east_bank_turn = target == EAST_BANK_BRIDGE_TURN or leg.index == 6 and target in SOUTHEAST_APPROACH
            aim_outgoing = next_point if not parking or leg.terrain == "courtyard" or inner_bank_turn else None
            bend = (abs(angle_diff_deg(bearing_deg(target, next_point), bearing_deg(seg_start, target)))
                    if next_point is not None else 0.)
            if bend >= 35 or leg.terrain == "road":
                bend_radius = min(bend_radius, .013)
            if relaxed_west:
                bend_radius = max(bend_radius, min(.025, distance(seg_start, target) * .55))
            if parking and target != INNER_FORK:
                # Brake on approach; the survey checks the settled world-map pose.
                bend_radius = min(.025, distance(seg_start, target) * .6)
            recent_positions: list[Point] = []
            stalled_after_gas = False
            reverse_attempts = 0
            reverse_origin = None
            bypass_aim = None
            waypoint_recoveries = 0
            recovered_heading = None
            bridge = target in BRIDGE_POINTS
            northeast = target in NORTHEAST_BRIDGE_DECK or target == NORTHEAST_BRIDGE_APPROACH
            straight_bridge = northeast or target in SOUTHEAST_BRIDGE_DECK
            if northeast:
                bridge_entry, bridge_end = NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT
                bridge_name, bridge_code, entry_clearance = "东北斜桥", "ne_bridge", .017
            elif straight_bridge:
                bridge_entry = (SOUTHEAST_BRIDGE_ENTRY[0], SOUTHEAST_BRIDGE_ENTRY[1] + SOUTHEAST_BRIDGE_LEFT_CLEARANCE)
                bridge_end = (SOUTHEAST_BRIDGE_EXIT[0], SOUTHEAST_BRIDGE_EXIT[1] + SOUTHEAST_BRIDGE_LEFT_CLEARANCE)
                bridge_name, bridge_code, entry_clearance = "东南桥", "se_bridge", .010
            bridge_exit = target in BRIDGE_EXITS
            narrow_approach = target in NARROW_ROAD_POINTS and not relaxed_west
            west_connector = target in WEST_CONNECTOR
            west_entry = leg.index == 1 and target in WEST_ENTRY_LANE
            constrained_bend = not relaxed_west and (west_entry or target in NORTH_CONNECTOR_TURN)
            road_map_checked = False
            final_pose_check = False
            barrel_bypass = False
            barrel_sign_reverses = 0
            lookahead = (.045 if relaxed_west or target == WEST_TURN_START or inner_bank_turn else .020 if west_entry else
                         .034 if target in SOUTHEAST_APPROACH else .025)
            centerline_tolerance = (.022 if relaxed_west else .010 if target == WEST_TURN_START else
                                    .005 if west_entry or west_connector else .012)
            travel_limit = (NARROW_MINIMAP_TRAVEL_LIMIT if bridge or narrow_approach or leg.terrain != "road"
                            else OPEN_ROAD_MINIMAP_TRAVEL_LIMIT)
            if bridge or narrow_approach or west_entry and not (parking or relaxed_west):
                bend_radius = min(bend_radius, .0065 if west_connector else .009)
            consecutive_misses = 0
            pose_miss_limit = 6
            turned_since_fix = False
            last_fix_at = getattr(game, "patrol_last_pose_at", None)

            best_remaining = distance(current_pos or seg_start, target)
            remaining_attempts = max_pulses_per_waypoint
            while remaining_attempts > 0:
                if pose_reader is None:
                    last_map_recovery = getattr(game, "patrol_last_map_recovery", None)
                    map_check_due = (time.monotonic() - getattr(game, "patrol_last_map_at", -float("inf"))
                                     >= PATROL_MAP_CHECK_INTERVAL)
                    can_relocalize = (last_map_recovery is None or current_pos is None
                                      or distance(last_map_recovery, current_pos) >= .015
                                      or (turned_since_fix and map_check_due))
                    pos, heading, in_vehicle = await read_vehicle_pose(game, last_position=current_pos,
                                                                       map_fallback=(consecutive_misses >= pose_miss_limit - 1
                                                                                     and can_relocalize),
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
                        state={"pulses": total_pulses, "stuck_recoveries": stuck_recoveries,
                               "heading": current_heading, "speed": getattr(game, "gate_speed_band", "unknown")},
                    )

                # Slow down even if this frame finishes a waypoint or loses the map fix.
                speed = getattr(game, "gate_speed_band", "unknown")
                if pose_reader is None and await _pause_for_enemy_bar(game):
                    recent_positions.clear()
                    continue
                if speed == "20+" or (pos is None and speed in PATROL_BRAKE_BANDS):
                    await game.browser.input.hold("Space", .22 if speed == "20+" else .10)

                if pos is not None:
                    remaining_attempts -= 1
                    if 5 <= consecutive_misses < 7 and pose_miss_limit > 6:
                        game.ctx.log(f"第 {leg.index} 段直路已重新读取小地图，继续行驶")
                    consecutive_misses = 0
                    pose_miss_limit = 6
                    turned_since_fix = False
                    last_fix_at = time.monotonic()
                    prev_pos = current_pos
                    current_pos = pos
                    after_reverse = reverse_origin is not None
                    if after_reverse:
                        dx, dy = (p - b for p, b in zip(pos, reverse_origin))
                        game.ctx.log(f"巡场 {leg.index} 段折点 {wp_idx} 倒车后，车位 {pos[0]:.3f},{pos[1]:.3f}，"
                                     f"位移 {dx:+.3f},{dy:+.3f}")
                        if distance(pos, reverse_origin) >= .008:
                            # A real retreat needs one forward attempt from its new position.
                            waypoint_recoveries = min(waypoint_recoveries, max_stuck_retries - 1)
                            best_remaining = segment_progress(pos, seg_start, target)["remaining"]
                            remaining_attempts = max_pulses_per_waypoint
                        reverse_origin = None
                    if not after_reverse and prev_pos is not None and .004 <= distance(prev_pos, pos) <= .030:
                        direction = bearing_deg(prev_pos, pos)
                        matches_previous = current_heading is not None and abs(angle_diff_deg(direction, current_heading)) <= 35.
                        if (heading is not None and speed == "1-9" and matches_previous
                                and abs(angle_diff_deg(heading, direction)) >= 125.):
                            game.ctx.log("小地图箭头与低速前进方向相反，按本次可确认的位移保持车头")
                            heading = direction % 360.
                        elif heading is None and (current_heading is None or abs(angle_diff_deg(direction, current_heading)) <= 40.):
                            heading = direction % 360.
                    if heading is not None:
                        current_heading = heading
                    ramp_foot = target == COURTYARD_RAMP_FOOT
                    if (pose_reader is None and (ramp_foot or target == COURTYARD_NORTHEAST_APPROACH)
                            and leg.terrain == "courtyard" and not road_map_checked
                            and distance(current_pos, target) <= (.031 if ramp_foot else .045)):
                        road_map_checked = True
                        stopped = await _brake_to_rest(game, "Space")
                        local = None if ramp_foot else await reanchor_patrol_checkpoint(
                            game, current_pos, target, current_heading, stopped, require_reference=True,
                        )
                        if local is None:
                            game.ctx.log("内院水泥坡前停车，用大地图核对坡口和车头" if ramp_foot else
                                         "营房东北角转弯前停车校准，防止小地图累计偏差")
                            local = await relocalize_patrol(game, parked=True)
                            if not ramp_foot:
                                remember_patrol_checkpoint(game, target, local[0])
                        current_pos, current_heading = local
                        recent_positions.clear()
                        continue
                    if target == SOUTHEAST_BRIDGE_APPROACH and current_heading is not None:
                        ahead, side, yaw, _ = _bridge_line(
                            current_pos, current_heading, SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT,
                        )
                        if -.035 <= ahead <= 0. and abs(side) <= .025 and abs(yaw) <= 50.:
                            # The next leg owns the final alignment on the east apron.
                            break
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

                    if straight_bridge and current_heading is not None:
                        course = current_heading
                        if bridge_heading is not None and abs(angle_diff_deg(course, bridge_heading)) <= 4.5:
                            # Ignore small arrow fluctuations while the wheels stay straight.
                            course = bridge_heading
                        along, lateral, yaw_error, exit_offset = _bridge_line(current_pos, course, bridge_entry, bridge_end)
                        target_along = _bridge_line(target, course, bridge_entry, bridge_end)[0]
                        if pose_reader is None and not bridge_approach_verified and -.075 <= along < 0.:
                            bridge_approach_verified = True
                            start_fix = getattr(game, "patrol_start_fix", None)
                            if speed == "zero" and start_fix is not None and distance(current_pos, start_fix[0]) <= .004:
                                current_pos, current_heading = start_fix
                            else:
                                game.ctx.log(f"{bridge_name}桥外核对车位和车头")
                                current_pos, current_heading = await relocalize_patrol(game, parked=speed == "zero")
                                speed = "zero"
                            along, lateral, yaw_error, exit_offset = _bridge_line(
                                current_pos, current_heading, bridge_entry, bridge_end,
                            )
                        if (target == bridge_end and along >= target_along and next_point is not None
                                and _on_outgoing_road(current_pos, target, next_point, .018)
                                and abs(angle_diff_deg(bearing_deg(target, next_point), current_heading)) <= 45.):
                            break
                        if (target == bridge_end and along >= target_along - .004
                                and abs(lateral) <= .010 and abs(yaw_error) <= 20.):
                            break
                        entry_yaw = 3. if not northeast and bridge_heading is None else 5.
                        aligned = (abs(yaw_error) <= entry_yaw and abs(lateral) <= BRIDGE_LANE
                                   and abs(exit_offset) <= BRIDGE_LANE)
                        on_deck = along >= (-entry_clearance if northeast else 0.)
                        if aligned and (bridge_heading is not None or along >= -.075):
                            if bridge_heading is None:
                                if pose_reader is None and speed != "zero":
                                    await _brake_to_rest(game, "Space")
                                    continue
                                game.ctx.log(f"{bridge_name}已对正，桥轴偏角 {yaw_error:+.1f}°，开始直线通过")
                                bridge_heading = current_heading
                            if along >= target_along - .004:
                                break
                            recent_positions.append(current_pos)
                            if len(recent_positions) > ROLLING_STUCK_WINDOW:
                                recent_positions.pop(0)
                            if (len(recent_positions) >= ROLLING_STUCK_WINDOW
                                    and is_stalled(recent_positions, min_displacement=.003)):
                                await _brake_to_rest(game, "Space")
                                if pose_reader is None and not bridge_motion_verified:
                                    bridge_motion_verified = True
                                    current_pos, current_heading = await relocalize_patrol(game, parked=True)
                                    fixed_along, _, _, fixed_exit = _bridge_line(
                                        current_pos, current_heading, bridge_entry, bridge_end,
                                    )
                                    if fixed_along > along + .006 or abs(fixed_exit) > BRIDGE_LANE:
                                        recent_positions.clear()
                                        continue
                                await safe_abort(game, f"overworld_v2_{bridge_code}_blocked", f"{bridge_name}直行受阻，已停车留图",
                                                 leg=leg, waypoint_index=wp_idx, position=current_pos,
                                                 state={"heading": current_heading, "speed": speed, "lateral": lateral})
                            speed_samples[speed] = speed_samples.get(speed, 0) + 1
                            if speed in PATROL_BRAKE_BANDS:
                                await game.browser.input.hold("Space", .20)
                            elif speed == "zero":
                                await _patrol_power(game, "w", .80 if not northeast and along < .010 else .55)
                                total_pulses += 1
                            elif speed == "1-9":
                                total_pulses += await _roll_straight(game, throttle_sec, coast_sec,
                                                                    speed_samples=speed_samples)
                            continue
                        at_bridge_lip = -.010 <= along < 0.
                        if bridge_heading is not None or on_deck or at_bridge_lip:
                            await _brake_to_rest(game, "Space")
                            fixed_along, fixed_side, fixed_yaw, _ = _bridge_line(
                                current_pos, current_heading, bridge_entry, bridge_end,
                            )
                            rear_at_entry = fixed_side - fixed_along * math.tan(math.radians(fixed_yaw))
                            retreat_progress = (bridge_previous_retreat is None
                                                or fixed_along <= bridge_previous_retreat - .005)
                            if (-.010 <= fixed_along <= .060 and bridge_retreats < 4 and retreat_progress
                                    and abs(fixed_yaw) <= 10. and abs(fixed_side) <= .010
                                    and abs(rear_at_entry) <= .010):
                                bridge_retreats += 1
                                bridge_previous_retreat = fixed_along
                                stuck_recoveries += 1
                                reverse_origin = current_pos
                                bridge_heading = None
                                bridge_approach_verified = False
                                recent_positions.clear()
                                game.ctx.log(f"{bridge_name}前方直行净空不足，车轮保持直线退回桥头")
                                await recover_from_stuck(game, stuck_recoveries, reverse_sec=2.)
                                continue
                            await safe_abort(game, f"overworld_v2_{bridge_code}_line", f"{bridge_name}未确认直线净空，已停车留图",
                                             leg=leg, waypoint_index=wp_idx, position=current_pos,
                                             state={"heading": current_heading, "speed": speed, "lateral": lateral,
                                                    "exit_offset": exit_offset, "yaw_error": yaw_error})
                        if (target == NORTHEAST_BRIDGE_APPROACH and along >= target_along
                                and abs(lateral) <= .022 and abs(yaw_error) <= 45.):
                            break
                        room_to_trim = -.050 <= along < -entry_clearance - .008
                        centered_trim = abs(lateral) <= BRIDGE_LANE and abs(yaw_error) <= 20.
                        if (room_to_trim and (after_reverse or centered_trim)
                                and abs(yaw_error) <= 50. and speed in ("zero", "1-9")):
                            # Finish the turn on dry ground before committing the steering.
                            aim = bridge_end if centered_trim else bridge_entry
                            correction = angle_diff_deg(bearing_deg(current_pos, aim), current_heading)
                            if 3. < abs(correction) <= 60.:
                                steer = "d" if correction > 0. else "a"
                                await _patrol_power(game, "w", .40, steer=steer)
                                total_pulses += 1
                                game.ctx.log(f"{bridge_name}桥外低速前摆，方向 {steer.upper()}，重新核对直行净空")
                                continue
                        if -.034 <= along and not on_deck:
                            if speed != "zero":
                                await _brake_to_rest(game, "Space")
                            if reverse_attempts >= 2:
                                await safe_abort(game, f"overworld_v2_{bridge_code}_alignment", f"{bridge_name}入口摆正失败，已停车留图",
                                                 leg=leg, waypoint_index=wp_idx, position=current_pos,
                                                 state={"heading": current_heading, "speed": "zero", "lateral": lateral})
                            reverse_origin = current_pos
                            reverse_attempts += 1
                            stuck_recoveries += 1
                            lateral_trim = abs(lateral) > BRIDGE_LANE
                            reverse_error = -yaw_error + (math.copysign(35., lateral) if lateral_trim else 0.)
                            await recover_from_stuck(game, stuck_recoveries, turn_error=reverse_error,
                                                     reverse_sec=2. if lateral_trim or abs(yaw_error) >= 22. else 1.20,
                                                     steer_while_reversing=True)
                            continue

                    exit_width = min(bend_radius, arrival_radius * .70)
                    if distance(current_pos, target) <= bend_radius:
                        break
                    if (parking and west_entry and next_point in WEST_CONNECTOR
                            and distance(current_pos, target) <= .033
                            and _on_outgoing_road(current_pos, target, next_point, .016)):
                        break
                    # A rolling car can pass a waypoint between two minimap frames.
                    # Advance only when the measured travel segment crossed its radius.
                    if prev_pos is not None and .003 < distance(prev_pos, pos) < .075:
                        crossed = segment_progress(target, prev_pos, pos)
                        if 0 < crossed["t_raw"] < 1 and crossed["deviation"] <= bend_radius:
                            break
                    if target in NORTH_CONNECTOR_TURN and not parking and current_heading is not None:
                        upcoming = leg.points[wp_idx:wp_idx + 4]
                        if any(_on_outgoing_road(current_pos, a, b, .015)
                               and abs(angle_diff_deg(bearing_deg(a, b), current_heading)) <= 45.
                               for a, b in zip(upcoming, upcoming[1:])):
                            break
                    proj = segment_progress(current_pos, seg_start, target)
                    if (target == CENTRAL_SOUTH_ENTRY and next_point == atlas(324, 506) and current_heading is not None
                            and .447 <= current_pos[0] <= .471 and .728 <= current_pos[1] <= .761
                            and abs(angle_diff_deg(0., current_heading)) <= 40.):
                        # The car has turned into the next leg's northbound lane before this short vertex.
                        break
                    if (inner_bank_turn and current_heading is not None and current_pos[0] >= target[0]
                            and _on_outgoing_road(current_pos, target, next_point, .016)
                            and abs(angle_diff_deg(bearing_deg(target, next_point), current_heading))
                            <= (105. if speed == "zero" else 65.)):
                        break
                    if (target == SHALLOW_WATER_EXIT and next_point is not None and current_heading is not None
                            and proj["t_raw"] >= 1.0
                            and _on_outgoing_road(current_pos, target, next_point, .030)
                            and abs(angle_diff_deg(bearing_deg(current_pos, next_point), current_heading)) <= 55.):
                        break
                    if relaxed_west and _can_follow_west_branch(current_pos, current_heading, target, next_point):
                        break
                    if (leg.terrain == "road" and not (bridge or fork_lane_corner or parking)
                            and next_point is not None and proj["t_raw"] >= .95):
                        upcoming = leg.points[wp_idx + 1:wp_idx + 3] or (next_point,)
                        lane_start = target
                        lane_heading = bearing_deg(seg_start, target)
                        ahead_on_road = False
                        for lane_end in upcoming:
                            heading_ahead = bearing_deg(lane_start, lane_end)
                            if lane_end in BRIDGE_POINTS or abs(angle_diff_deg(heading_ahead, lane_heading)) >= 65.:
                                break
                            next_lane = segment_progress(current_pos, lane_start, lane_end)
                            width = ROAD_REJOIN_LIMIT
                            next_lane_fraction = .10
                            if narrow_approach or west_entry:
                                heading_error = (abs(angle_diff_deg(heading_ahead, current_heading))
                                                 if current_heading is not None else 180.)
                                width = .028 if heading_error <= 45. else .016
                                if west_entry and not (proj["t_raw"] >= 1.15 and heading_error <= 28.):
                                    width = .014 if heading_error <= 42. else .008
                                if west_connector and heading_error <= 35.:
                                    next_lane_fraction = .06
                            if (next_lane_fraction <= next_lane["t_raw"] <= 1.
                                    and next_lane["deviation"] < min(width, proj["deviation"])):
                                ahead_on_road = True
                                break
                            lane_start, lane_heading = lane_end, heading_ahead
                        if ahead_on_road:
                            game.ctx.log(f"已过第 {leg.index} 段折点 {wp_idx}，沿前方中线修正")
                            break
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
                        if (leg.terrain == "road" and (not bridge or bridge_exit) and not (narrow_approach or west_entry)
                                and not entry_turn and not entry_lane and bend < 65
                                and current_heading is not None
                                and abs(angle_diff_deg(outgoing_heading, current_heading)) < (50 if bend < 35 else 35)):
                            # Once aligned with the next section, follow its lane
                            # instead of looping back around a nearby atlas vertex.
                            exit_width = max(exit_width, .019 if bend < 35 else .015)
                        if _on_outgoing_road(current_pos, target, next_point, exit_width):
                            break
                    if (leg.terrain == "road" and not bridge and not (narrow_approach or west_entry) and not parking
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
                    if len(recent_positions) > ROLLING_STUCK_WINDOW:
                        recent_positions.pop(0)
                    if recovered_heading is not None and current_heading is not None:
                        previous_error = abs(angle_diff_deg(bearing_deg(current_pos, target), recovered_heading))
                        current_error = abs(angle_diff_deg(bearing_deg(current_pos, target), current_heading))
                        if previous_error - current_error >= 30:
                            waypoint_recoveries = min(waypoint_recoveries, max_stuck_retries - 1)
                            recent_positions.clear()
                            recovered_heading = None
                    tolerance = .004 if speed == "zero" else .0025
                    stall_window = ROLLING_STUCK_WINDOW if pose_reader is None and speed == "1-9" and not bridge else STUCK_WINDOW
                    if (speed not in PATROL_BRAKE_BANDS and len(recent_positions) >= stall_window
                            and is_stalled(recent_positions[-stall_window:], min_displacement=tolerance)):
                        if (pose_reader is None and relaxed_west and speed == "1-9" and not stalled_after_gas
                                and current_heading is not None and distance(current_pos, target) >= .045
                                and abs(angle_diff_deg(bearing_deg(seg_start, target), current_heading)) <= 20.
                                and proj["deviation"] <= .024):
                            # A rolling car can advance before the minimap yields a new position.
                            # Give the straight one short pulse before treating it as a stall.
                            recent_positions.clear()
                            await pulse_throttle(game, min(throttle_sec, PATROL_GAS_TAP), min(coast_sec, ROLLING_COAST_LIMIT))
                            stalled_after_gas = True
                            total_pulses += 1
                            continue
                        west_needs_map = west_recovery and (
                            not relaxed_west or proj["deviation"] > .014 or stalled_after_gas
                        )
                        courtyard_turn_stall = (leg.terrain == "courtyard" and (bend >= 35. or parking)
                                                and speed == "zero" and stalled_after_gas
                                                and distance(current_pos, target) <= .060)
                        east_bank_stall = east_bank_turn and speed == "zero" and stalled_after_gas
                        if (pose_reader is None and not road_map_checked and can_relocalize and map_check_due
                                and (bridge or west_needs_map or courtyard_turn_stall or east_bank_stall)):
                            road_map_checked = True
                            game.ctx.log(f"第 {leg.index} 段折点 {wp_idx} 确认车位停滞，停车复核一次")
                            current_pos, current_heading = await relocalize_patrol(game, parked=speed == "zero")
                            recent_positions.clear()
                            continue
                        if waypoint_recoveries >= max_stuck_retries:
                            if (pose_reader is None and not final_pose_check and speed == "zero"
                                    and leg.terrain == "road" and not bridge and distance(current_pos, target) <= .060):
                                final_pose_check = True
                                estimated = current_pos
                                current_pos, current_heading = await relocalize_patrol(game, parked=True)
                                if (distance(current_pos, estimated) >= .008
                                        and segment_progress(current_pos, seg_start, target)["deviation"] <= MAX_ROAD_DEVIATION):
                                    recent_positions.clear()
                                    continue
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
                                    "heading": current_heading,
                                    "speed": speed,
                                },
                            )
                        stuck_recoveries += 1
                        waypoint_recoveries += 1
                        recent_positions.clear()
                        aim = lane_aim(current_pos, seg_start, target, entry_turn=entry_turn,
                                       outgoing=aim_outgoing,
                                       heading=current_heading if leg.terrain == "road" and not (bridge or narrow_approach) else None,
                                       lookahead=lookahead, centerline_tolerance=centerline_tolerance)
                        error = angle_diff_deg(bearing_deg(current_pos, aim), current_heading) if current_heading is not None else 0.
                        steering = ("d" if error > 0 else "a") if abs(error) > 8 else None
                        stalled_speed = getattr(game, "gate_speed_band", None)
                        if stalled_speed in ("zero", "1-9"):
                            at_entry = leg.index == 1 and wp_idx == 1
                            can_reverse = leg.terrain != "water_crossing" and not bridge
                            retry_reverse = reverse_attempts == 1 and not at_entry
                            if can_reverse and ((stalled_after_gas and reverse_attempts == 0) or retry_reverse):
                                longer_reverse = retry_reverse
                                fork_turn = at_entry and abs(error) >= 45
                                reverse_seconds = .75 if longer_reverse else .45
                                if west_recovery and current_heading is not None:
                                    bypass_aim = west_bypass_aim(current_pos, seg_start, target, fork_lane_corner,
                                                                reverse_attempts + 1)
                                    error = angle_diff_deg(bearing_deg(current_pos, bypass_aim), current_heading)
                                    reverse_seconds = 1.20 if longer_reverse else .90
                                if fork_turn:
                                    reverse_seconds = .65
                                if stalled_speed == "1-9":
                                    await _brake_to_rest(game, "Space")
                                reverse_origin = current_pos
                                await recover_from_stuck(
                                    game, stuck_recoveries, at_entry=at_entry, turn_error=error,
                                    reverse_sec=reverse_seconds,
                                    steer_while_reversing=longer_reverse or fork_turn or west_recovery,
                                )
                                if longer_reverse:
                                    recovered_heading = current_heading
                                reverse_attempts += 1
                                stalled_after_gas = False
                            else:
                                near_parking = parking and distance(current_pos, target) < bend_radius * 1.5
                                if target == COURTYARD_RAMP and abs(error) <= 45.:
                                    await _patrol_power(game, "w", 1.05, steer=steering if abs(error) > 15. else None)
                                    game.ctx.log("内院坡道已限速补油并核对位移")
                                elif west_connector:
                                    await _patrol_power(game, "w", 1.05, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                elif narrow_approach and abs(error) > 30:
                                    await pulse_throttle(game, .42, coast_sec, steer_key=steering, steer_seconds=.42)
                                elif leg.terrain == "water_crossing" and abs(error) <= 65:
                                    await _patrol_power(game, "w", .85, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log("浅水岸边零速，补油并核对位移")
                                elif fork_lane_corner or (at_entry and (entry_turn or abs(error) >= 45)):
                                    gas = .64 if abs(error) >= 45 else .54
                                    await _patrol_power(game, "w", gas, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log("第一岔口给油转向，确认左支的起步位移")
                                elif (leg.terrain == "road" and not (entry_lane or entry_turn or near_parking)
                                      or leg.terrain == "courtyard" and not near_parking and abs(error) <= 45):
                                    # Four separate starts lose momentum on the camp inclines.
                                    gas = .68 if abs(error) >= 45 or steering is None else .42
                                    await _patrol_power(game, "w", gas, steer=steering)
                                    await asyncio.sleep(coast_sec)
                                    game.ctx.log(f"巡场零速且车位未动，补油最多 {gas:.2f} 秒后复测")
                                else:
                                    game.last_parked_world_map = None
                                    await patrol_start_taps(game.browser.input, steering, count=2, seconds=.20)
                                    game.ctx.log("巡场零速且车位未动，短点油补坡")
                                stalled_after_gas = True
                        else:
                            await pulse_throttle(game, PATROL_TURN_GAS_TAP if steering else PATROL_GAS_TAP,
                                                 coast_sec, steer_key=steering, steer_seconds=.24)
                        continue
                else:
                    consecutive_misses += 1
                    if heading is not None and current_heading is not None:
                        turned_since_fix |= abs(angle_diff_deg(heading, current_heading)) >= 20.
                    lane_bearing = bearing_deg(seg_start, target)
                    west_coast = (relaxed_west and next_point is not None and bend < 22.
                                  and current_pos is not None and heading is not None and not turned_since_fix
                                  and last_fix_at is not None and time.monotonic() - last_fix_at <= 3.4
                                  and abs(angle_diff_deg(lane_bearing, heading)) <= 15.
                                  and distance(current_pos, next_point) >= .045
                                  and segment_progress(current_pos, seg_start, target)["deviation"] <= .015)
                    if pose_reader is None and consecutive_misses == 1 and west_coast and speed in ("zero", "1-9"):
                        pose_miss_limit = 8
                    if turned_since_fix or speed in PATROL_BRAKE_BANDS:
                        pose_miss_limit = 6
                    straight_coast = (speed == "1-9" and current_pos is not None and current_heading is not None
                                      and leg.terrain == "road" and not (bridge or parking or narrow_approach or west_entry)
                                      and not turned_since_fix and distance(current_pos, target) >= .048
                                      and segment_progress(current_pos, seg_start, target)["deviation"] <= .008
                                      and abs(angle_diff_deg(bearing_deg(seg_start, target), current_heading)) <= 8.)
                    if pose_reader is None and west_coast and consecutive_misses <= 3 and speed in ("zero", "1-9"):
                        if speed == "1-9":
                            await pulse_throttle(game, min(throttle_sec, PATROL_GAS_TAP), min(coast_sec, ROLLING_COAST_LIMIT))
                            total_pulses += 1
                        elif consecutive_misses == 1:
                            await _patrol_power(game, "w", .50)
                            total_pulses += 1
                    elif (pose_reader is None and relaxed_west and consecutive_misses == 1 and heading is not None
                          and not turned_since_fix and last_fix_at is not None and time.monotonic() - last_fix_at <= 3.4
                          and current_pos is not None and .030 <= distance(current_pos, target) <= .070
                          and segment_progress(current_pos, seg_start, target)["deviation"] <= .026
                          and speed in ("zero", "1-9")):
                        error = angle_diff_deg(bearing_deg(current_pos, target), heading)
                        if abs(error) <= 36.:
                            steer = ("d" if error > 0 else "a") if abs(error) > 8. else None
                            await _patrol_power(game, "w", .72, steer=steer, steer_seconds=.30)
                            total_pulses += 1
                    elif (pose_reader is None and consecutive_misses == 1 and straight_coast and heading is not None
                            and last_fix_at is not None and time.monotonic() - last_fix_at <= STRAIGHT_FIX_GRACE_SECONDS
                            and abs(angle_diff_deg(bearing_deg(seg_start, target), heading)) <= 8.):
                        # A short known straight can take one crawl pulse before the next fix.
                        # No estimated waypoint is credited and another missed frame adds no throttle.
                        await pulse_throttle(game, min(throttle_sec, PATROL_GAS_TAP), min(coast_sec, ROLLING_COAST_LIMIT))
                        total_pulses += 1
                    if (consecutive_misses >= (4 if straight_coast or west_coast else 2) and pose_reader is None
                            and speed in ("1-9", "10-19", "20+")):
                        await _brake_to_rest(game, "Space")
                    if consecutive_misses >= pose_miss_limit:
                        if (pose_reader is None and relaxed_west and not final_pose_check and current_pos is not None
                                and heading is not None and speed != "unknown"
                                and segment_progress(current_pos, seg_start, target)["deviation"] <= .055):
                            # The failure screenshot would require the same map read. Reuse its settled
                            # pose once for recovery if the car is still in the current road corridor.
                            final_pose_check = True
                            position, yaw = await relocalize_patrol(game, parked=speed == "zero")
                            current_pos, current_heading, speed = position, yaw, "zero"
                            if segment_progress(position, seg_start, target)["deviation"] <= .055:
                                consecutive_misses = 0
                                recent_positions.clear()
                                continue
                        if pose_reader is None and speed != "zero":
                            await _brake_to_rest(game, "Space")
                        await safe_abort(
                            game,
                            "overworld_v2_position_unknown",
                            f"路段 {leg.from_name}->{leg.to_name} 连续无法读取小地图坐标",
                            evidence_label="overworld_v2_pos_lost",
                            leg=leg,
                            waypoint_index=wp_idx,
                            position=current_pos,
                            state={"consecutive_misses": consecutive_misses, "heading": current_heading, "speed": speed},
                        )
                    continue

                anchor = current_pos or seg_start
                aim = lane_aim(anchor, seg_start, target, entry_turn=entry_turn,
                               outgoing=aim_outgoing,
                               heading=current_heading if leg.terrain == "road" and not (bridge or narrow_approach) else None,
                               lookahead=lookahead, centerline_tolerance=centerline_tolerance)
                if relaxed_west and west_entry and ROAD_EDGE < proj["deviation"] <= .045:
                    # The old short projection can point almost sideways from the shoulder.
                    aim = target
                at_shallow_bank = target == SHALLOW_WATER_EXIT and shallow_bank_recovery(anchor)
                if at_shallow_bank and anchor[1] > .285:
                    aim = target
                if target in CENTRAL_SOUTH_CRATE_CURVE and .540 <= anchor[0] <= .608 and anchor[1] < target[1]:
                    # Keep the right side clear of the crates on the way back from the east bridge.
                    aim = (target[0], target[1] + .009)
                if barrel_bypass and (anchor[0] >= .280 or anchor[1] <= .644):
                    barrel_bypass = False
                    bypass_aim = None
                if bypass_aim is not None and current_heading is not None:
                    bypass_error = abs(angle_diff_deg(bearing_deg(anchor, bypass_aim), current_heading))
                    if distance(anchor, bypass_aim) < .014 or bypass_error >= 100.:
                        bypass_aim = None
                    else:
                        aim = bypass_aim
                target_bearing = bearing_deg(anchor, aim)
                if current_heading is None:
                    await safe_abort(game, "overworld_v2_vehicle_heading_unknown", "未确认警车车头朝向", leg=leg)
                delta = angle_diff_deg(target_bearing, current_heading)
                until_target = distance(anchor, target)
                on_connector_straight = west_connector and until_target >= .040 and proj["deviation"] <= .006
                deadband = (4 if bridge or narrow_approach and not on_connector_straight else
                            18 if leg.terrain == "water_crossing" else 8)
                steer_key = ("d" if delta > 0 else "a") if abs(delta) > deadband else None
                speed_samples[speed] = speed_samples.get(speed, 0) + 1
                bridge_entry_turn = target == NORTHEAST_BRIDGE_APPROACH
                at_west_barrels = (relaxed_west and target == WEST_BARREL_CORNER
                                   and .249 <= anchor[0] <= .277 and .641 <= anchor[1] <= .677
                                   and 300. <= current_heading <= 352. and delta >= 17.
                                   and speed == "zero" and reverse_attempts == 0)
                central_south_turn = target == CENTRAL_SOUTH_TURN and leg.terrain == "road" and next_point is not None
                at_east_bank = (east_bank_turn and .852 <= anchor[0] <= .906
                                and .705 <= anchor[1] <= .740 and 170. <= current_heading <= 260.)
                at_central_south_shoulder = (central_south_turn and target[0] - .034 <= anchor[0] < target[0]
                                             and target[1] <= anchor[1] <= target[1] + .029
                                             and 250. <= current_heading <= 325. and delta >= 65.)
                east_row_restart = (leg.terrain == "courtyard" and target == COURTYARD_EASTBOUND_TURN
                                    and speed == "zero" and reverse_attempts == 0)
                at_courtyard_rocks = (east_row_restart and distance(anchor, seg_start) <= .019
                                      and anchor[1] < seg_start[1] - .002 and 0. <= current_heading <= 55.
                                      and delta >= 30.)
                at_courtyard_barrel = (east_row_restart and .485 <= anchor[0] <= .500 and .655 <= anchor[1] <= .668
                                       and 65. <= current_heading <= 100. and delta <= -12.)
                at_courtyard_north_turn = (leg.terrain == "courtyard" and target == COURTYARD_NORTHBOUND_ENTRY
                                           and distance(anchor, seg_start) <= .035 and 38. <= current_heading <= 104.
                                           and delta <= -38.
                                           and speed == "zero" and reverse_attempts == 0)
                courtyard_west_turn = (leg.terrain == "courtyard" and seg_start == atlas(305, 279)
                                       and distance(anchor, seg_start) <= .028 and delta <= -40.)
                at_courtyard_west_turn = (courtyard_west_turn and 290. <= current_heading <= 341.
                                          and delta <= -65. and speed == "zero" and reverse_attempts == 0)
                west_row_restart = (leg.terrain == "courtyard" and speed == "zero" and reverse_attempts == 0
                                    and 130. <= current_heading <= 205.)
                at_courtyard_west_wall = (west_row_restart and target == atlas(287, 329)
                                          and target[0] - .040 <= anchor[0] <= target[0] - .018
                                          and target[1] - .027 <= anchor[1] <= target[1] + .006 and delta <= -20.)
                at_west_row_rocks = (west_row_restart and target == atlas(289, 366)
                                     and target[0] + .014 <= anchor[0] <= target[0] + .035
                                     and target[1] - .039 <= anchor[1] <= target[1] - .014 and delta >= 30.)
                at_ramp_shoulder = (target == COURTYARD_RAMP_FOOT and leg.terrain == "courtyard"
                                    and abs(anchor[0] - target[0]) <= .015
                                    and target[1] + .009 <= anchor[1] <= target[1] + .036
                                    and 25. <= current_heading <= 130. and delta <= -30.
                                    and speed == "zero" and reverse_attempts == 0)
                at_inner_corner = (parking and target == COURTYARD_PARK and leg.terrain == "courtyard"
                                   and target[0] <= anchor[0] <= target[0] + .042
                                   and target[1] + .047 <= anchor[1] <= target[1] + .078
                                   and 25. <= current_heading <= 115. and delta <= -55.
                                   and speed == "zero" and reverse_attempts == 0)
                if courtyard_west_turn and after_reverse and speed == "zero":
                    if prev_pos is not None and distance(prev_pos, anchor) < .004 and reverse_attempts == 1:
                        reverse_origin = anchor
                        reverse_attempts += 1
                        stuck_recoveries += 1
                        game.ctx.log("西排路肩短倒未移开，换一侧方向松开车尾")
                        await recover_from_stuck(game, stuck_recoveries, turn_error=-delta,
                                                 reverse_sec=2., steer_while_reversing=True)
                    else:
                        await _patrol_power(game, "w", .80, steer="a")
                        total_pulses += 1
                    continue
                bank_turn_limit = -42. if anchor[1] > .285 else -65.
                if (at_shallow_bank and delta <= bank_turn_limit and 38. <= current_heading <= 135.
                        and speed in ("zero", "1-9") and reverse_attempts == 0):
                    if speed == "1-9":
                        await _brake_to_rest(game, "Space")
                    reverse_origin = anchor
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                    game.ctx.log("浅水已到岸边，短倒向岸上摆正")
                    reverse_sec = 1.85 if anchor[1] > .285 and current_heading >= 90. else 1.25
                    await recover_from_stuck(game, stuck_recoveries, turn_error=delta,
                                             reverse_sec=reverse_sec, steer_while_reversing=True)
                    continue
                if at_west_barrels:
                    reverse_origin = anchor
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    barrel_bypass = True
                    bypass_aim = (.288, .668)
                    recent_positions.clear()
                    game.ctx.log("西侧土路贴到左侧油桶，带方向短倒，为右侧回路留出空间")
                    await recover_from_stuck(game, stuck_recoveries, turn_error=delta,
                                             reverse_sec=2., steer_while_reversing=True)
                    continue
                if (target == NORTH_CONNECTOR_ENTRY and reverse_attempts == 0 and speed == "zero"
                        and .341 <= anchor[0] <= .405 and .240 <= anchor[1] <= .274
                        and 35. <= current_heading <= 100. and delta >= 42.):
                    reverse_origin = anchor
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                    game.ctx.log("西北路口偏到弯外路肩，带方向短倒再接向东土路")
                    await recover_from_stuck(game, stuck_recoveries, turn_error=delta,
                                             reverse_sec=1.65, steer_while_reversing=True)
                    continue
                if (target == atlas(378, 502) and .553 <= anchor[0] <= .578 and .725 <= anchor[1] <= .748
                        and 220. <= current_heading <= 260. and speed == "zero" and reverse_attempts == 0):
                    reverse_origin = anchor
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                    game.ctx.log("中央南入口前右侧贴到木箱，短倒后向左并回土路")
                    await recover_from_stuck(game, stuck_recoveries, turn_error=min(delta, -25.),
                                             reverse_sec=1.60, steer_while_reversing=True)
                    continue
                if (target == WEST_BARREL_CORNER and speed == "zero"
                        and .282 <= anchor[0] <= .303 and .632 <= anchor[1] <= .658
                        and 26. <= current_heading <= 70. and delta <= -30.):
                    needs_straight_back = (barrel_sign_reverses == 1 and after_reverse and prev_pos is not None
                                           and distance(prev_pos, anchor) < .004)
                    if barrel_sign_reverses == 0 or needs_straight_back:
                        barrel_sign_reverses += 1
                        reverse_origin = anchor
                        reverse_attempts = 2
                        stuck_recoveries += 1
                        recent_positions.clear()
                        game.ctx.log("西侧转向牌前先直退腾出空间" if needs_straight_back else
                                     "西侧弯道接近转向牌，短倒把车头摆回土路")
                        await recover_from_stuck(game, stuck_recoveries, turn_error=0. if needs_straight_back else delta,
                                                 reverse_sec=2. if needs_straight_back else 1.55,
                                                 steer_while_reversing=not needs_straight_back)
                        continue
                if (barrel_bypass and speed in ("zero", "1-9") and (current_heading >= 335. or current_heading <= 65.)
                        and .652 <= anchor[1] <= .706 and 15. <= delta <= 95.):
                    await _patrol_power(game, "w", .92, steer="d", steer_seconds=.72)
                    total_pulses += 1
                    continue
                can_back_for_turn = ((bridge_entry_turn and until_target <= .065 and proj["deviation"] <= .045
                                      or at_east_bank or at_central_south_shoulder)
                                     and abs(delta) >= 65. and speed in ("zero", "1-9") and reverse_attempts < 2)
                if (can_back_for_turn or at_courtyard_rocks or at_courtyard_barrel
                        or at_courtyard_north_turn or at_courtyard_west_turn
                        or at_courtyard_west_wall or at_west_row_rocks or at_ramp_shoulder or at_inner_corner):
                    if speed == "1-9":
                        await _brake_to_rest(game, "Space")
                    reverse_origin = anchor
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                    if at_east_bank:
                        game.ctx.log("东岸急弯接近水边，短倒向干地摆正，再接东南桥入口")
                    elif at_central_south_shoulder:
                        game.ctx.log("中央南入口拐过头，短倒回土路，再接向北的支路")
                    elif at_courtyard_rocks:
                        game.ctx.log("营房东南排转弯贴近石堆，短倒回到土路再向东")
                    elif at_courtyard_barrel:
                        game.ctx.log("营房东南排贴近墙边油桶，短倒后从左侧回到土路")
                    elif at_courtyard_north_turn:
                        game.ctx.log("营房东排北转角短倒松开墙边，摆正后向北")
                    elif at_courtyard_west_turn:
                        game.ctx.log("营房西北转角短倒摆正，接向南的西排土路")
                    elif at_courtyard_west_wall or at_west_row_rocks:
                        game.ctx.log("营房西排偏到障碍旁，短倒摆正后驶回土路")
                    elif at_ramp_shoulder:
                        game.ctx.log("内院坡边短倒松开障碍，向前调整车头接入坡口")
                    elif at_inner_corner:
                        game.ctx.log("内院北转角短倒离开屋角，再向停车点收正")
                    await recover_from_stuck(game, stuck_recoveries, turn_error=delta,
                                             reverse_sec=1.35 if at_courtyard_barrel else 2., steer_while_reversing=True)
                    continue
                edge = WEST_CRAWL_WIDTH if relaxed_west and not west_entry and abs(delta) < 90. else ROAD_EDGE
                maximum_deviation = WEST_CRAWL_LIMIT if relaxed_west else MAX_ROAD_DEVIATION
                off_road = leg.terrain == "road" and not bridge and proj["deviation"] > edge
                west_shoulder = (west_entry and proj["t_raw"] >= 1. and proj["deviation"] >= .023
                                 and abs(delta) >= 60.)
                parked_map = getattr(game, "last_parked_world_map", None)
                verified_stop = (speed == "zero" and parked_map is not None and time.monotonic() - parked_map[0] <= 6.
                                 and distance(anchor, parked_map[1]) <= .003)
                if (off_road and (proj["deviation"] > ROAD_REJOIN_LIMIT or abs(delta) >= 90. or west_shoulder)
                        and pose_reader is None and not (road_map_checked or verified_stop)):
                    road_map_checked = True
                    current_pos, current_heading = await relocalize_patrol(game, parked=speed == "zero")
                    recent_positions.clear()
                    continue
                if (off_road and not fork_lane_corner
                        and (proj["deviation"] > maximum_deviation or abs(delta) >= 90. or west_shoulder)):
                    shoulder_recovery = west_entry and reverse_attempts < (2 if relaxed_west else 1)
                    if shoulder_recovery and speed == "1-9" and proj["deviation"] <= MAX_ROAD_DEVIATION:
                        await _brake_to_rest(game, "Space")
                        continue
                    if (shoulder_recovery and speed == "zero"
                            and proj["deviation"] <= MAX_ROAD_DEVIATION):
                        back_fraction = max(0., proj["t_clamped"] - .045 / distance(seg_start, target))
                        back_point = tuple(a + back_fraction * (b - a) for a, b in zip(seg_start, target))
                        if abs(angle_diff_deg(bearing_deg(anchor, back_point), current_heading + 180.)) <= 45.:
                            lane_turn = angle_diff_deg(bearing_deg(seg_start, target), current_heading)
                            reverse_origin = anchor
                            reverse_attempts += 1
                            stuck_recoveries += 1
                            recent_positions.clear()
                            game.ctx.log(f"第 {leg.index} 段偏到路肩，短倒回土路再向前修正")
                            await recover_from_stuck(game, stuck_recoveries, turn_error=lane_turn,
                                                     reverse_sec=1.30 if relaxed_west and abs(delta) >= 85. else .75,
                                                     steer_while_reversing=True)
                            continue
                    if pose_reader is None and speed != "zero":
                        await _brake_to_rest(game, "Space")
                    await safe_abort(
                        game, "overworld_v2_road_deviation", "车辆偏出道路，当前车头无法沿前方车道并回",
                        leg=leg, waypoint_index=wp_idx, position=anchor,
                        state={"deviation": proj["deviation"], "heading": current_heading,
                               "target_heading": target_bearing, "speed": speed},
                    )
                if (entry_turn and target == FORK_LANE_CORNERS[0] and total_pulses == 0 and speed == "zero"
                        and at_calibrated_fork_start(anchor, current_heading)):
                    game.ctx.log("从实测停车位复现左转，驶入左支后核对位置")
                    await _replay_fork_turn(game)
                    if pose_reader is None:
                        await _brake_to_rest(game, "Space")
                        current_pos, current_heading = await relocalize_patrol(game, parked=True)
                    total_pulses += 1
                    continue
                step = distance(recent_positions[-1], recent_positions[-2]) if len(recent_positions) >= 2 else 0.
                near_bend = until_target <= arrival_radius + 2 * step and bend >= 35
                open_lane = (leg.terrain != "water_crossing" and not (bridge or narrow_approach or entry_lane or parking)
                             and not near_bend and until_target >= (.028 if bend < 30. else .045)
                             and proj["deviation"] <= (.022 if relaxed_west else .010))
                kmh = getattr(game, "patrol_speed_kmh", None)
                rolling_without_meter = entry_lane and speed == "unknown" and step >= .005
                fork_shoulder = fork_lane_corner and proj["deviation"] > .024 and abs(delta) >= 72.
                sharp_fork_turn = fork_lane_corner and (not entry_turn or fork_shoulder) and abs(delta) >= 55
                tight_road_turn = leg.terrain == "road" and near_bend and bend >= 65 and abs(delta) >= 35
                turn_time = min(.50, abs(delta)*steer_gain/100)
                if constrained_bend and abs(delta) >= 25.:
                    turn_time = min(.70, abs(delta) * .018)
                if abs(delta) > 60 and not bridge and leg.terrain != "water_crossing" and speed in ("zero", "1-9"):
                    turn_time = min(1.15, abs(delta)/95)
                east_fork_start = (entry_turn and wp_idx == first_waypoint and total_pulses == 0 and speed == "zero"
                                   and .520 <= anchor[0] <= .531 and .930 <= anchor[1] <= .966
                                   and 8. <= current_heading <= 45. and delta <= -55.)
                if east_fork_start:
                    reverse_origin = anchor
                    reverse_sec = 1.80 if current_heading >= 20. else .90
                    await recover_from_stuck(game, 1, turn_error=delta, reverse_sec=reverse_sec, steer_while_reversing=True)
                    reverse_attempts += 1
                    stuck_recoveries += 1
                    recent_positions.clear()
                elif (sharp_fork_turn and (abs(delta) >= 85 or fork_shoulder) and speed in ("zero", "1-9")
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
                    gas = .44 if speed == "zero" else .16
                    await _patrol_power(game, "w", gas, steer=steer_key)
                elif pose_reader is None and open_lane and speed == "10-19" and abs(delta) <= 32.:
                    if kmh is None or kmh > PATROL_ROAD_MAX_KMH:
                        await game.browser.input.hold("ShiftLeft", .12)
                    elif steer_key:
                        await game.browser.input.hold(steer_key, min(.25, turn_time))
                    else:
                        await asyncio.sleep(.05)
                elif (speed in PATROL_BRAKE_BANDS or rolling_without_meter
                      or (sharp_fork_turn and speed == "1-9")):
                    brake_seconds = (.40 if sharp_fork_turn else .16 if entry_lane and steer_key else
                                     .26 if off_road or tight_road_turn or constrained_bend or (leg.index == 1 and near_bend) else
                                     .14 if near_bend or bridge or abs(delta) >= 35 else .10)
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
                elif off_road and not fork_lane_corner:
                    gas = .44 if speed == "zero" else .12
                    await _patrol_power(game, "w", gas, steer=steer_key)
                    await asyncio.sleep(coast_sec)
                elif (target == WEST_BARREL_CORNER and .274 <= anchor[0] <= .320 and anchor[1] >= .668
                      and 295. <= current_heading <= 330. and delta >= 12. and speed in ("zero", "1-9")):
                    await _patrol_power(game, "w", .76, steer="d", steer_seconds=.64)
                elif (target == WEST_BARREL_CORNER and .278 <= anchor[0] <= .297 and .645 <= anchor[1] <= .669
                      and 15. <= current_heading <= 65. and delta <= -16. and speed in ("zero", "1-9")):
                    await _patrol_power(game, "w", .75, steer="a", steer_seconds=.68)
                elif (target in (COURTYARD_RAMP_SLOPE, COURTYARD_RAMP) and speed in ("zero", "1-9")
                      and proj["deviation"] <= .013 and abs(delta) <= 45.):
                    if target == COURTYARD_RAMP:
                        await _patrol_power(game, "w", 1.85, steer=steer_key, steer_seconds=.64,
                                            brake_bands=("20+",) if abs(delta) <= 20. else PATROL_BRAKE_BANDS)
                    else:
                        await _patrol_power(game, "w", .85, steer=steer_key)
                elif pose_reader is None and speed in ("zero", "1-9") and open_lane and steer_key is None:
                    gas = throttle_sec if kmh is not None and kmh < PATROL_ROAD_MIN_KMH else min(throttle_sec, .19)
                    total_pulses += await _roll_straight(game, gas, coast_sec, speed_samples=speed_samples, road_speed=True) - 1
                elif pose_reader is None and speed in ("zero", "1-9") and open_lane and abs(delta) <= 32.:
                    await _patrol_power(game, "w", .74, steer=steer_key, steer_seconds=turn_time, road_speed=True)
                elif leg.terrain == "water_crossing" and speed in ("zero", "1-9") and abs(delta) <= 55.:
                    await _patrol_power(game, "w", .88, steer=steer_key, steer_seconds=turn_time,
                                        road_speed=abs(delta) <= 25.)
                elif (pose_reader is None and speed == "1-9" and kmh is not None and kmh < PATROL_ROAD_MIN_KMH
                      and abs(delta) <= 30. and until_target >= .030 and proj["deviation"] <= .022
                      and not (bridge or entry_lane or parking)):
                    await _patrol_power(game, "w", .46, steer=steer_key, steer_seconds=turn_time,
                                        road_speed=open_lane)
                elif speed == "zero":
                    gas = .55 if west_connector else .36
                    if open_lane and steer_key is None:
                        gas = .76
                    if parking:
                        gas = min(gas, throttle_sec)
                    await _patrol_power(game, "w", gas, steer=steer_key)
                elif (entry_lane or tight_road_turn or constrained_bend and abs(delta) >= 30.) and speed == "1-9":
                    if steer_key:
                        await game.browser.input.hold(steer_key, turn_time)
                    await asyncio.sleep(min(coast_sec, ROLLING_COAST_LIMIT))
                elif target == SHALLOW_WATER_EXIT and speed == "1-9" and abs(delta) >= 25.:
                    await game.browser.input.hold(steer_key, max(.42, turn_time))
                elif (bridge_entry_turn or east_bank_turn or central_south_turn) and speed == "1-9" and abs(delta) >= 28.:
                    await game.browser.input.hold(steer_key, max(.55, turn_time))
                else:
                    gas = min(throttle_sec, PATROL_TURN_GAS_TAP if steer_key else PATROL_GAS_TAP)
                    settle = min(coast_sec, ROLLING_COAST_LIMIT) if speed == "1-9" else coast_sec
                    if steer_key and turn_time > gas:
                        ctl = game.browser.input
                        await ctl.key_down(steer_key)
                        try:
                            await pulse_throttle(game, gas, 0)
                            await asyncio.sleep(turn_time - gas)
                        finally:
                            await ctl.key_up(steer_key)
                        await asyncio.sleep(settle)
                    else:
                        await pulse_throttle(game, gas, settle, steer_key=steer_key,
                                             steer_seconds=turn_time)
                total_pulses += 1
                if total_pulses % 6 == 1:
                    speed_label = speed if kmh is None else f"{kmh} km/h"
                    game.ctx.log(f"巡场 {leg.index} 段折点 {wp_idx}，车位 {anchor[0]:.3f},{anchor[1]:.3f}，"
                                 f"折点坐标 {target[0]:.3f},{target[1]:.3f}，"
                                 f"车头 {current_heading:.0f}°，目标 {target_bearing:.0f}°，"
                                 f"方向 {(steer_key or '—').upper()}，仪表 {speed_label}，距中线 {proj['deviation']:.3f}")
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
                        state={"target": list(target), "pulses": total_pulses, "heading": current_heading,
                               "speed": getattr(game, "gate_speed_band", "unknown")},
                    )
            backing_steer = None
            if leg.terrain == "courtyard" and target in COURTYARD_TURN_SPACE:
                incoming = leg.points[max(0, wp_idx - 3)]
                backing_steer = courtyard_backing_steer(current_pos, current_heading, incoming, target, next_point)
            if settle_stop or backing_steer:
                await _brake_to_rest(game, "Space")
                if backing_steer:
                    turn = abs(angle_diff_deg(bearing_deg(target, next_point), current_heading))
                    await _patrol_power(game, "s", 2. if turn >= 65. else .90, steer=backing_steer)
                    await _brake_to_rest(game, "Space")
                    game.ctx.log("中央营房借转弯余量短倒，已刹停并准备接下一个方向")
            marker = BRIDGE_MARKERS.get(target)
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
        west_connector = outgoing in WEST_CONNECTOR
        sharp_handoff = outgoing is not None and abs(angle_diff_deg(
            bearing_deg(leg.end, outgoing), bearing_deg(leg.points[-2], leg.end)
        )) >= (65 if west_connector else 90)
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
        already_entered_branch = west_connector and _can_follow_west_branch(result.position, result.heading, leg.end, outgoing)
        if sharp_handoff and pose_reader is None and leg.end not in COURTYARD_SETTLE_STOPS and not already_entered_branch:
            stopped = await _brake_to_rest(game, "Space")
            uncertain_west_stop = west_connector and (result.heading is None or distance(result.position, leg.end) > .022)
            if uncertain_west_stop or getattr(game, "patrol_odometry_distance", 0.) >= NARROW_MINIMAP_TRAVEL_LIMIT:
                local = await reanchor_patrol_checkpoint(game, result.position, leg.end, result.heading, stopped)
                if local is None:
                    position, heading = await relocalize_patrol(game, parked=True)
                    remember_patrol_checkpoint(game, leg.end, position)
                else:
                    position, heading = local
                result = replace(result, position=position, heading=heading)
                results[-1] = result
        if on_leg_done is not None:
            await on_leg_done(result)
    return results
