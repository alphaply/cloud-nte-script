"""Continuous driving on the player's camp circuit, with fixed encounter stops."""

import asyncio
import math
import time
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.minimap import VEHICLE_CENTER, vehicle_minimap_gray
from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld.overworld_patrol import arrow
from cloud_nte.runtime.browser import TaskError

from .doorstep import METER, MINIMAP, _position_fix, _turn_seconds
from .driving import SOUTHEAST_BRIDGE_LEFT_CLEARANCE, CruiseResult, _bridge_line
from .routes import (
    BRIDGE_POINTS,
    CAMP_BRIDGE_MARKERS,
    CAMP_NORTHEAST_BAY,
    CAMP_NORTHEAST_BRIDGE_STOP,
    CAMP_NORTHWEST_APPROACH,
    CAMP_NORTHWEST_BAY,
    CAMP_NORTHWEST_EXIT,
    CAMP_NORTHWEST_PIVOT,
    CAMP_RAMP_CREST,
    CAMP_RAMP_TURN,
    CAMP_REVERSE_BAYS,
    CAMP_SOUTH_RAMP,
    CAMP_SOUTH_RAMP_BEND,
    CAMP_SOUTH_RAMP_CREST,
    CAMP_SOUTH_RAMP_STRAIGHT,
    CAMP_SOUTH_ROCK_EXIT,
    CAMP_SOUTH_ROCK_OUTSIDE,
    CAMP_SOUTHEAST_BAY,
    EAST_BANK_BRIDGE_TURN,
    EAST_BANK_GUIDE,
    NORTHEAST_BRIDGE_DECK,
    NORTHEAST_BRIDGE_ENTRY,
    NORTHEAST_BRIDGE_EXIT,
    SOUTHEAST_BRIDGE_APPROACH,
    SOUTHEAST_BRIDGE_ENTRY,
    SOUTHEAST_BRIDGE_EXIT,
    Point,
    angle_diff_deg,
    bearing_deg,
    distance,
    path_progress,
    segment_progress,
)
from .speed_control import ImpactPause, control_lead, dashboard_kmh
from .vehicle_control import _brake_to_rest, driving_sample, vehicle_map_fix
from .vision import (
    DRIVE_HELP_ROI,
    camp_driver_controls,
    cruiser_speed_band,
    police_driver_meter,
    vehicle_minimap_fix,
    vehicle_minimap_step,
)

# Repeated stationary HUD samples in the demonstration, snapped to its marked road.
# A point is visited only once on the ordered route, even when two branches meet.
WAIT_POINTS = {(3, 8), (4, 5), (4, 7), (4, 12), (7, 6), (7, 8), (7, 13), (9, 2),
               (10, 1), (11, 2), (12, 8), (13, 2), (13, 9), (14, 2)}
WAIT_SECONDS = 6.
REVERSE_STOP_RADIUS = .012
CENTRAL_PARKING_RADIUS = .060
REVERSE_STOP_TOLERANCE = .045
# The 19:58 parked map placed the car on the grass beside the reverse bay.
NORTHWEST_EAST_SHOULDER = (.4531, .3633)
# The north road and northeast crossing in the demonstration independently
# measured .00086–.00090 map units per km/h-second between stopped map fixes.
CAMP_UNITS_PER_KMH_SECOND = .00087
CONTROL_PERIOD = .13
NORTH_RETURN_LANE_RADIUS = .027
SOUTH_RAMP_DIRT_Y = .642
SOUTH_RAMP_TURN_X = .514
NORTH_RETURN_REVERSE_SECONDS = (1.0, 1.5, 2.6, 3.8)
CAMP_REVERSE_SECONDS = (1.6, 2.5, 3.5, 4.5)
CAMP_REVERSE_DISTANCES = (.010, .017, .024, .032, .040)
SOUTHEAST_BRIDGE_AXIS = bearing_deg(SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)
SOUTHEAST_BRIDGE_LENGTH = distance(SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)
SOUTHEAST_EXIT_RECOVERY = .075
SOUTHEAST_ENTRY_YAW = 12.
TURN_CHECK_RADIUS = .030
NORTHEAST_BRIDGE_AXIS = bearing_deg(NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
NORTHEAST_BRIDGE_LENGTH = distance(NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)

# First and last guide (inclusive), maximum travel since the stopped map.
# The lamp, hairpin and fork span two legs. A photograph between them does
# not reset travel or make the parallel road on the minimap a better fix.
ROAD_ANCHORS = {
    2: ((5, 8, .220),),
    3: ((1, 2, .220), (6, 8, .105), (9, 9, .065)),
    4: ((6, 7, .090), (13, 15, .220)),
    5: ((1, 2, .220),),
    6: ((1, 3, .060), (9, 13, .260)),
    7: ((1, 2, .260), (3, 6, .220)),
    10: ((2, 4, .125),),
    12: ((9, 11, .050),),
    14: ((3, 7, .095),),
    16: ((4, 11, .220),),
}


@dataclass(frozen=True)
class BayLane:
    """The usable reversing area and the far edge of the narrow exit."""
    stop: Point
    mouth: Point
    last_index: int
    clearance: float
    speed: float

    @property
    def axis(self):
        return bearing_deg(self.stop, self.mouth) % 360.

    def departure(self, point, heading):
        along, lateral, yaw, projected = _bridge_line(point, heading, self.stop, self.mouth)
        remaining = distance(self.stop, self.mouth) - along
        # A few millimetres on the map are localization noise. Stay parallel
        # through the opening, then progressively pick up the centreline.
        margin = self.clearance * max(0., min(1., 1. + remaining / .025))
        correction = lateral - max(-margin, min(margin, lateral))
        trim = math.degrees(math.atan2(correction, max(.022, remaining)))
        aim = self.axis - max(-28., min(28., trim))
        return aim, remaining, lateral, yaw, projected

    def reverse(self, point, heading, speed):
        along, lateral, yaw, _ = _bridge_line(point, heading, self.stop, self.mouth)
        if speed < 6. and (abs(lateral) <= .010 or abs(yaw) > 60.):
            return heading
        # Unwind the steering before the rear axle reaches the stop.
        trim = math.degrees(math.atan2(lateral, max(.023, along)))
        return self.axis + max(-42., min(42., trim))


# The northwest marker is behind the sign. Use the open branch on its east
# side for the manoeuvre, retaining the original demonstration as a reference.
BAY_LANES = {
    CAMP_SOUTHEAST_BAY: BayLane((.607, .659), (.607, .583), 2, .002, 19.),
    CAMP_NORTHEAST_BAY: BayLane(CAMP_NORTHEAST_BAY, (.606, .432), 5, .006, 19.),
    CAMP_NORTHWEST_BAY: BayLane((.447, .363), CAMP_NORTHWEST_EXIT, 1, .003, 15.),
}


def driving_target(position, points, index, lookahead):
    start, end = points[index - 1:index + 1]
    projection = segment_progress(position, start, end)
    anchor = projection["closest"]
    for target in points[index:]:
        length = distance(anchor, target)
        if length > lookahead:
            return tuple(a + (b - a) * lookahead / length for a, b in zip(anchor, target))
        lookahead -= length
        anchor = target
    return points[-1]


def south_ramp_lane_x(y):
    # At the foot of the slab x=.540 rode the west rubble and .550
    # tipped right beside the drum. Blend back to the recorded crest.
    x, crest_y = CAMP_SOUTH_RAMP_CREST
    return x + min(.006, max(0., (y - crest_y) * .28))


def south_ramp_retreat(point, heading):
    # A .011 retreat from y=.618 left the front wheels on the incline.
    # At the foot of the slab we may still be turning in from the west.
    # Extend a straight reverse only when the rear also stays in the gap.
    x, y = point
    yaw_limit = 35. if y >= CAMP_SOUTH_RAMP_STRAIGHT[1][1] else 15.
    if abs(angle_diff_deg(heading, 0.)) > yaw_limit:
        return 0.
    yaw = math.radians(heading)
    travel = (SOUTH_RAMP_DIRT_Y + .003 - y) / math.cos(yaw)
    rear_x = x - travel * math.sin(yaw)
    if (0. < travel <= CAMP_REVERSE_DISTANCES[-1] and
            min(x, rear_x) >= .530 and max(x, rear_x) <= .555):
        return travel
    return 0.


def south_ramp_runup_pose(point, heading):
    # In the apron, check the projected front wheels against the east fence.
    along, lateral, yaw, projected = _bridge_line(point, heading, CAMP_SOUTH_RAMP_STRAIGHT[0], CAMP_SOUTH_RAMP_CREST)
    # Farther east, reverse only on the exposed dirt, with the rear
    # pointing back into the lane. There is rubble beside the incline.
    wide = .634 <= point[1] <= .647 and .028 < lateral <= .036 and 0. <= yaw <= 35.
    return (-.022 <= along <= .007 and (.006 <= lateral <= .028 or wide)
            and abs(yaw) <= 35. and projected > .016)


def passed_bend(point, start, end, following, radius, *, axis_radius=None):
    # The southern ramp runs due north. Its ordinary arrival radius starts on
    # the incline, where braking can strand the front axle. Cross the crest first.
    if end == CAMP_SOUTH_RAMP_CREST and point[1] > end[1]:
        return False
    if end in CAMP_SOUTH_RAMP_BEND:
        # Steering follows the flat dirt north of the brick corner. A car
        # passing on that line can miss the entire radius of the first guide.
        lane = segment_progress(point, (end[0], SOUTH_RAMP_DIRT_Y),
                                (CAMP_SOUTH_RAMP_STRAIGHT[0][0], SOUTH_RAMP_DIRT_Y))
        if lane["t_raw"] >= 0. and lane["deviation"] <= radius:
            return True
        # On the incline the last dirt-road markers are behind the axle.
        climb = segment_progress(point, CAMP_SOUTH_RAMP_STRAIGHT[0], CAMP_SOUTH_RAMP_CREST)
        if climb["t_raw"] >= 0. and climb["deviation"] <= .018:
            return True
    if end in (CAMP_SOUTH_ROCK_OUTSIDE, CAMP_SOUTH_ROCK_EXIT):
        if (end == CAMP_SOUTH_ROCK_OUTSIDE and CAMP_SOUTH_ROCK_EXIT[0] - .008 <= point[0] <= .469
                and .640 <= point[1] < .653):
            # Already on the dirt beside the exit. Continuing toward the
            # outside marker here sent the car into the brick corner.
            return True
        if end == CAMP_SOUTH_ROCK_EXIT and point[1] < .653:
            # Once east of the rock on the dirt lane, do not chase the exit
            # marker back towards the brick wall.
            return point[0] >= .469 and point[1] >= .635
        if point[0] >= end[0] and .653 <= point[1] <= .682:
            # The eastbound car has passed this marker on the clear side.
            return True
    def on_axis():
        return axis_radius is None or segment_progress(point, start, end)["deviation"] <= axis_radius

    if distance(point, end) <= radius:
        return on_axis()
    here = segment_progress(point, start, end)
    if here["t_raw"] >= 1. and here["deviation"] <= radius * 1.5:
        return on_axis()
    if following is None:
        return False
    ahead = segment_progress(point, end, following)
    return (here["t_raw"] > .65 and ahead["t_raw"] > .08 and
            ahead["deviation"] < min(radius * 1.5, here["deviation"]) and on_axis())


def northeast_reverse_needs_runup(point, heading):
    # The dirt lane is diagonal. Keep steering while there is room, then
    # check the car and its projected reverse path against the same lane.
    lane = BAY_LANES[CAMP_NORTHEAST_BAY]
    along, lateral, yaw, _ = _bridge_line(point, heading, lane.stop, lane.mouth)
    if along > 2 * REVERSE_STOP_RADIUS:
        return False
    rear = lateral - max(0., along) * math.sin(math.radians(yaw))
    overshot = along < 0. and distance(point, lane.stop) > REVERSE_STOP_RADIUS
    return overshot or abs(yaw) > 55. or max(abs(lateral), abs(rear)) > .014


def beyond_bridge_entrance(point, middle):
    deck = segment_progress(point, SOUTHEAST_BRIDGE_ENTRY, middle)
    return 0. < deck["t_raw"] <= 1. and deck["deviation"] <= .008


def on_east_bridge_mouth(point, heading):
    # A late turn can miss both east-bank guides and still join the painted
    # lane. Only accept the start of the deck, well before the drum stop.
    along, lateral, yaw, _ = _bridge_line(point, heading, SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)
    return 0. < along <= .021 and abs(lateral) <= .008 and abs(yaw) <= 18.


def at_east_bank_rocks(point, heading):
    # The c2e7eb3d stopped map and scene locate the rocks on the inside
    # fork. Only the north-facing pose has clear dirt behind the car.
    x, y = point
    return .853 <= x <= .871 and .527 <= y <= .550 and 5. <= heading % 360. <= 48.


def east_bank_reverse_rejoin(point, heading, points):
    """A 10.5 retreat can end one segment behind the usual P3–P6 window."""
    if (segment_progress(point, points[4], points[5])["deviation"] <= .075
            or path_progress(point, points[3:7])["deviation"] <= .023):
        return False
    lane = segment_progress(point, points[2], points[3])
    return (0. <= lane["t_raw"] <= 1. and lane["deviation"] <= .023
            and abs(angle_diff_deg(bearing_deg(points[2], points[3]), heading)) <= 80.)


async def back_around_east_bank_rocks(car):
    """Turn the rear south, then east along the short spur to the main lane."""
    origin, nose = car.position, math.radians(car.heading)
    deadline = time.monotonic() + 5.
    try:
        while time.monotonic() < deadline:
            x, y = car.position
            if not (.840 <= x < .895 - car.advance and .519 <= y < .584 - car.advance):
                break
            # At the stone the nose points NE. Steering right in reverse
            # swings it toward the west while the rear follows the spur.
            await car.keys(248., 8., reverse=True)
            await asyncio.sleep(CONTROL_PERIOD)
            await car.measure(reverse=True)
    finally:
        await car.game.browser.input.release()
    await car.relocalize()
    dx, dy = (a - b for a, b in zip(car.position, origin))
    backed = dy * math.cos(nose) - dx * math.sin(nose)
    car.game.ctx.log(f"东岸石堆停车实退 {backed:.3f}，向东 {dx:.3f}，向南 {dy:.3f}")
    return backed >= CAMP_REVERSE_DISTANCES[0] - .003 and dx > 0. and dy > 0.


def at_northeast_stop(point, *, stalled=False):
    # The painted point lies left of the axis. A centered car can miss the
    # small bend radius despite already crossing its station.
    along, lateral, _, _ = _bridge_line(point, NORTHEAST_BRIDGE_AXIS,
                                         NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    return along >= (-.012 if stalled else .006) and abs(lateral) <= .020


def northeast_turn_start(point):
    # Successful arcs started .006–.013 west of the extended bridge axis.
    # At y=.240 the old fixed x=.817 leaves only .002 of turning room.
    _, lateral, _, _ = _bridge_line(point, NORTHEAST_BRIDGE_AXIS,
                                     NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    dy = (NORTHEAST_BRIDGE_EXIT[1] - NORTHEAST_BRIDGE_ENTRY[1]) / NORTHEAST_BRIDGE_LENGTH
    return max(.807, min(.817, point[0] + (lateral - .008) / dy))


def northeast_bridge_guidance(point, heading):
    along, lateral, yaw, _ = _bridge_line(point, heading, NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    # Completed runs tracked just left of the axis past the traffic drums.
    trim = math.degrees(math.atan2(lateral + .003, .040))
    course = NORTHEAST_BRIDGE_AXIS - max(-10., min(10., trim))
    centered_entry = -.003 <= along <= .026 and abs(lateral) <= .008
    aligned = abs(lateral) <= .013 and abs(yaw) <= (36. if centered_entry else 28.)
    return along, course, aligned


def northeast_approach(point, heading):
    """Look along the left half of the lane instead of chasing the painted stop."""
    along, lateral, yaw, _ = _bridge_line(point, heading, NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    trim = math.degrees(math.atan2(lateral + .006, .045))
    course = NORTHEAST_BRIDGE_AXIS - max(-9., min(9., trim))
    projected = lateral + .020 * math.sin(math.radians(yaw))
    # With the nose across the verge a second W command can put the car
    # below the rail. Brake on the apron and decide from the stopped map.
    unsafe = along >= -.020 and (abs(yaw) > 28. or abs(projected) > .014)
    return course, unsafe


def northeast_parked_on_lane(point, heading):
    along, lateral, yaw, _ = _bridge_line(point, heading, NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    # At rest there is no braking travel. Check only the first crawl,
    # preserving the measured 123° departure from the centre of the deck.
    projected = lateral + .014 * math.sin(math.radians(yaw))
    return (-.003 <= along <= .026 and abs(projected) <= .013
            and northeast_bridge_guidance(point, heading)[2])


def _on_east_apron(along, lateral, yaw):
    # The grass beside the approach is still open before the left rail.
    # Check the first .006 of travel even if the steering has not taken up.
    return (-.022 <= along <= -.004 and -.016 <= lateral < -.013 and -6. <= yaw <= 22.
            and lateral + .006 * math.sin(math.radians(yaw)) >= -.016)


def bridge_adjustment(point, heading, *, entrance):
    """Only request a crawl if the projected short move stays inside the approach or lane."""
    along, lateral, yaw, _ = _bridge_line(point, heading, NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
    if entrance:
        if along <= -.008 and _on_east_apron(along, lateral, yaw):
            # At (.85458,.28491), 153°, steer back towards the lane before
            # the rail begins. A new stopped fix must still pass the deck test.
            return False, NORTHEAST_BRIDGE_AXIS + 18., min(.011, -along - .003)
        if not (-.022 <= along <= .035 and abs(lateral) <= .013 and abs(yaw) <= 48.):
            return None
        if (along < -.003 and abs(yaw) <= 20.
                and abs(lateral + .010 * math.sin(math.radians(yaw))) <= .013):
            return False, northeast_bridge_guidance(point, heading)[1], .010
        travel = .010 if along < -.003 else min(.012, along + .009)
        if abs(lateral - travel * math.sin(math.radians(yaw))) > .013:
            return None
        return True, NORTHEAST_BRIDGE_AXIS, travel
    # Past the drums, a slight turn in reverse pulls the rear away from the rail.
    if not (.040 <= along <= NORTHEAST_BRIDGE_LENGTH - .006 and abs(lateral) <= .016 and abs(yaw) <= 10.):
        return None
    if abs(lateral - .014 * math.sin(math.radians(yaw))) > .016:
        return None
    return True, NORTHEAST_BRIDGE_AXIS + max(-16., min(16., lateral * 1100.)), .014


async def adjust_on_bridge(car, adjustment, *, entrance):
    reverse, aim, travel = adjustment
    start = car.position
    from_apron = entrance and not reverse and _on_east_apron(
        *_bridge_line(start, car.heading, NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)[:3])
    deadline = time.monotonic() + 2.4
    try:
        while time.monotonic() < deadline and distance(start, car.position) < travel:
            await car.keys(aim, 7., reverse=reverse)
            await asyncio.sleep(.13)
            band = await car.measure(reverse=reverse)
            if band in (None, "unknown") or car.observed_heading is None:
                break
            along, lateral, yaw, _ = _bridge_line(car.position, car.observed_heading,
                                                  NORTHEAST_BRIDGE_ENTRY, NORTHEAST_BRIDGE_EXIT)
            if from_apron and _on_east_apron(along, lateral, yaw):
                continue
            if abs(lateral) > (.013 if entrance else .016) or abs(yaw) > (48. if entrance else 22.):
                break
    finally:
        await car.game.browser.input.release()


def southeast_bridge_course(point, *, reverse=False):
    along, lateral, _, _ = southeast_line(point, SOUTHEAST_BRIDGE_AXIS)
    # The rail prevents a car below the deck from moving back across its side.
    if reverse and along > 0. and abs(lateral) > .014:
        return SOUTHEAST_BRIDGE_AXIS
    if not reverse:
        # The westbound lane passes just south of the barrels along the north
        # rail (clean passes measured y=.714–.718) while keeping clear of the
        # south concrete kerb at y=.725–.729.
        lateral += SOUTHEAST_BRIDGE_LEFT_CLEARANCE
        if along >= 0. and lateral < 0.:
            # Pull away from the south kerb sooner than we steer towards it.
            return SOUTHEAST_BRIDGE_AXIS - max(-11., math.degrees(math.atan2(lateral, .025)))
    limit = 12. if along >= 0. else 20.
    lead = .040
    if not reverse and along < -.016 and lateral > 0.:
        # Starting at (.866,.686), even 239° left the car on the north
        # verge. Aim across the dirt, then unwind before the bridge lip.
        lead = max(.025, -along - .020)
        limit = min(42., 20. + 1000. * (-along - .016))
    trim = max(-limit, min(limit, math.degrees(math.atan2(lateral, lead))))
    return SOUTHEAST_BRIDGE_AXIS + (trim if reverse else -trim)


def southeast_line(point, heading):
    return _bridge_line(point, heading, SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)


def at_southeast_stop(point, target, *, advance=0.):
    """Trigger the mid-deck stop by along-bridge station so lateral error cannot skip it."""
    along, lateral, _, _ = southeast_line(point, SOUTHEAST_BRIDGE_AXIS)
    stop_along, _, _, _ = southeast_line(target, SOUTHEAST_BRIDGE_AXIS)
    return stop_along - .007 - advance <= along <= stop_along + .030 and abs(lateral) <= .020


def southeast_exit_course(point):
    # Beyond the drums both rails are symmetric. Hold the bridge axis inside
    # the centered ±.003 corridor and steer firmly away from either kerb once outside it.
    _, lateral, _, _ = southeast_line(point, SOUTHEAST_BRIDGE_AXIS)
    correction = lateral - max(-.003, min(.003, lateral))
    return SOUTHEAST_BRIDGE_AXIS - max(-9., min(9., math.degrees(math.atan2(correction, .025))))


async def realign_southeast_exit(car, leg, index, used, limit):
    """Back into the lane only while the rear projects onto the same deck."""
    start, _, _, _ = southeast_line(car.position, car.heading)
    # Unlike a free road there is no space to rock sideways or push forward
    # from a kerb. Stop after at most two attempts, with a fixed retreat goal.
    for _ in range(min(2, limit - used)):
        along, lateral, yaw, _ = southeast_line(car.position, car.heading)
        remaining = .014 - (start - along)
        rear = lateral - remaining * math.tan(math.radians(yaw))
        if (not .048 <= along < distance(SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)
                or abs(yaw) > 35. or abs(lateral) > .014 or abs(rear) > .010
                or remaining <= 0.):
            break
        used += 1
        car.game.ctx.log(f"东南桥西段偏航或受阻，沿桥面短倒回正 {used}/{limit}")
        await back_to_clearance(car, SOUTHEAST_BRIDGE_AXIS, 0,
                                stop_at=car.position[0] + remaining, seconds=2.5)
        backed, lateral, yaw, _ = southeast_line(car.position, car.heading)
        travel = start - backed
        car.game.ctx.log(f"东南桥西段停车实退 {travel:.3f}，横偏 {lateral:.3f}，偏航 {yaw:.1f}°")
        if .007 <= travel <= .028 and abs(lateral) <= .009 and abs(yaw) <= 18.:
            return used
    await fail_parked_leg(car, leg, index, "东南桥西段停车地图未确认桥面净空和回正距离",
                          code="overworld_v2_bridge_off_deck")


def unsafe_bridge_entry(point, heading):
    along, lateral, yaw, _ = southeast_line(point, heading)
    # At or past the east lip there is no turning room left between the north
    # barrels and the south concrete kerb. Require tight alignment on the deck.
    if along > -.004:
        if lateral > .005 or lateral < -.007 or abs(yaw) > 15.:
            return True
        if (lateral < -.004 and yaw < -8.) or (lateral > .003 and yaw > 8.):
            return True
        return False
    # On the immediate east apron, stay close enough to the bridge corridor to
    # finish straightening before the front wheels reach the lip.
    if along >= -.016:
        if abs(lateral) > .008 or abs(yaw) > 30.:
            return True
        if (lateral < -.005 and yaw < -22.) or (lateral > .005 and yaw > 22.):
            return True
        return False
    return abs(yaw) > 35. or abs(lateral) > .014


def bridge_anchor(leg, index, travel):
    # The camp road mask removes the central 18 px (about .158 world units),
    # larger than either deck. Keep the stopped map as the anchor in both
    # gears until the next stop, including short retreats from a kerb.
    if leg.index == 9 and index >= 2:
        return travel < (.090 if index == 2 else .145)
    if leg.index == 10 and index >= 7:
        return travel < .085
    return leg.index == 11 and travel < (.115 if index <= 2 else .105)


def at_west_tower(point, heading):
    # Southern support of the red tower. Farther north a reverse could
    # trap the rear axle behind the support.
    x, y = point
    return .036 <= x <= .054 and .578 <= y <= .596 and abs(angle_diff_deg(heading, 0.)) <= 30.


async def back_from_west_tower(car, leg, index, used, limit):
    """Leave room to turn onto the dirt east of the post, verified by a stopped map."""
    x0, y0 = car.position
    first_attempt = used
    while used < limit:
        used += 1
        car.game.ctx.log(f"西侧瞭望塔前偏左，回正倒出右绕空间 {used}/{limit}")
        await back_to_clearance(car, 0., axis=1, stop_at=.616, seconds=4.)
        x, y = car.position
        if not (.030 <= x <= .076 and y0 - .003 <= y <= .641 and abs(angle_diff_deg(car.heading, 0.)) <= 40.):
            break
        if y >= .606 and y - y0 >= .014:
            car.game.ctx.log(f"西侧瞭望塔实退 {y-y0:.3f}，车位 {x:.3f},{y:.3f}，从支架东侧土路接回")
            return used
        if used - first_attempt >= 2 and distance((x0, y0), car.position) < .003:
            break
    await fail_parked_leg(car, leg, index, "瞭望塔前停车地图未确认右绕空间")


async def south_turn_runup(car, leg, used, limit):
    # Previous clean exits faced 287–302°. At (.466,.792), 267°,
    # steering immediately still put the left wheels on the rubble at
    # (.448,.776), where neither a steered nor a straight reverse moved.
    start_x, start_y = car.position
    if not (.451 <= start_x < .474 and .783 <= start_y <= .808 and 235. <= car.heading < 283.):
        return used
    first_attempt = used
    while used < limit:
        used += 1
        car.game.ctx.log(f"中央南口车头仍朝西，先向东倒出转弯空间 {used}/{limit}")
        aim = 297. if used == first_attempt + 1 else car.heading
        await back_to_clearance(car, aim, axis=0, stop_at=max(.481, start_x + .012), seconds=3.)
        x, y = car.position
        if not (start_x - .003 <= x <= .506 and .778 <= y <= .818 and 230. <= car.heading <= 345.):
            break
        if x >= .474 and x - start_x >= .007:
            car.game.ctx.log(f"中央南口停车地图确认东退 {x-start_x:.3f}，车头 {car.heading:.0f}°，接回北向车道")
            return used
        if used - first_attempt >= 2:
            break
    await fail_parked_leg(car, leg, 8, "中央南口停车地图未确认北转空间")


def on_northwest_east_shoulder(point):
    return point[0] > CAMP_NORTHWEST_BAY[0] + .022 and distance(point, NORTHWEST_EAST_SHOULDER) <= .012


def in_northwest_branch(point):
    x, y = CAMP_NORTHWEST_BAY
    return (abs(point[0] - x) <= .022 and y - .016 <= point[1] <= y + .020
            or on_northwest_east_shoulder(point))


class CampCar:
    def __init__(self, game, source, position, heading):
        self.game, self.source = game, source
        self.position, self.heading = position, heading
        self.waypoint = None
        self.pixels = np.zeros((1012, 1044, 3), np.uint8)
        self.last_road = 0.
        self.last_rejected = -math.inf
        self.peak = 0
        self.meter_relocalized = False
        self.turn_limits = 0
        self.reset_clock()

    def reset_clock(self):
        self.period = CONTROL_PERIOD
        self.frame_age = 0.
        self.slow_until = self.straight_until = self.turn_until = 0.
        self.turn_key = None
        self.advance = 0.
        self.impact = ImpactPause()
        self.meter_kmh = None
        self.gray = None
        self.pending_heading = None
        self.heading_at = None
        self.observed_heading = None
        self.speed = 0.
        self.yaw_rate = 0.
        self.travel = 0.
        self.previous = self.last_hud = self.last_speed = time.monotonic()

    def update_timing(self, dt, frame_age):
        self.period += .25 * (dt - self.period)
        self.frame_age = max(0., frame_age)
        # The normal 130 ms loop can briefly miss a frame. Sustained slow
        # feedback on the north descent left W+D down past the hairpin.
        if self.period >= .205 or frame_age >= .18:
            self.slow_until = time.monotonic() + 1.5
        self.advance = control_lead(self.speed, self.period, frame_age, CAMP_UNITS_PER_KMH_SECOND)

    def observe_heading(self, heading, dt, now):
        self.observed_heading = heading
        if heading is None:
            return 0.
        change = angle_diff_deg(heading, self.heading)
        elapsed = max(dt, now-self.heading_at) if self.heading_at is not None else dt
        if abs(change) < max(20., min(60., elapsed * 140.)):
            self.heading = heading
            self.heading_at = now
            self.pending_heading = None
            return change * dt / max(.001, elapsed)
        previous = self.pending_heading
        self.pending_heading = (heading, now)
        # A collision can turn the nose in one frame. Keep filtering an isolated
        # jump, but accept a new direction observed in consecutive fresh frames.
        gap = now - previous[1] if previous else 0.
        if previous and 0. < gap <= .65 and abs(angle_diff_deg(heading, previous[0])) <= max(10., min(35., gap*125.)):
            self.heading = heading
            self.heading_at = now
            self.pending_heading = None
            self.yaw_rate = 0.
        return 0.

    def guarded_steering(self):
        if self.waypoint is None:
            return False
        leg, index = self.waypoint
        return (leg.index in (10, 11, 12) or (leg.index == 9 and index >= 2)
                or (leg.index == 3 and 3 <= index <= 9)
                or (leg.index == 16 and 4 <= index <= 9)
                or (leg.index == 15 and index <= BAY_LANES[CAMP_NORTHEAST_BAY].last_index))

    def on_narrow_bridge(self):
        return bool(self.waypoint and (
            self.waypoint[0].index == 11 or (self.waypoint[0].index == 9 and self.waypoint[1] >= 3)
        ))

    def keep_throttle_on_trim(self):
        if self.on_narrow_bridge():
            return self.speed < 8.
        if not self.waypoint or self.waypoint[0].index != 17 or self.speed >= 16.:
            return False
        # At 17.14 a steering timeout cut W for .42 s at 9 km/h. The
        # car stalled on the slope. Keep only an already held throttle
        # while the nose and axle are lined up below the crest.
        leg, index = self.waypoint
        x, y = self.position
        # Allow the tail of a measured turn towards north. At 33° with
        # -32°/s of yaw the next trim was already unwinding on the slab.
        yaw = angle_diff_deg(self.heading, 0.)
        closing = abs(yaw + .22 * self.yaw_rate) < abs(yaw)
        front = x + .020 * math.sin(math.radians(yaw))
        return (leg.points[index] in CAMP_SOUTH_RAMP_STRAIGHT
                and CAMP_SOUTH_RAMP_CREST[1] < y <= SOUTH_RAMP_DIRT_Y
                and abs(yaw) <= (35. if closing else 20.)
                and min(x, front) >= .535 and max(x, front) <= .552)

    async def driving_feedback(self):
        # A slow but successful video read used to keep W/D down until the
        # next control decision. Release during the read, not just after it.
        if self.waypoint is None or self.game is None:
            return await driving_sample(self.game, self.source, self.previous, self.position)
        ctl = self.game.browser.input
        if not ctl.held.intersection({"w", "s", "a", "d"}):
            return await driving_sample(self.game, self.source, self.previous, self.position)
        feedback_deadline = self.previous + .40
        # Consecutive fresh frames can all command the same key. The
        # continuous steering deadline must not slide with each capture.
        read = asyncio.create_task(driving_sample(self.game, self.source, self.previous, self.position))
        try:
            if self.turn_key in ctl.held and self.turn_until < feedback_deadline:
                await asyncio.wait({read}, timeout=max(0., self.turn_until - time.monotonic()))
                now = time.monotonic()
                if self.turn_until <= now < feedback_deadline and self.turn_key in ctl.held:
                    # A 130 ms trim must not also chop the throttle into
                    # 130 ms taps on the uphill deck (observed 0–2 km/h).
                    if "w" in ctl.held and self.keep_throttle_on_trim():
                        await ctl.key_up(self.turn_key)
                    else:
                        await ctl.release()
                    self.turn_limits += 1
                    self.straight_until = now + .22
            if not read.done():
                await asyncio.wait({read}, timeout=max(0., feedback_deadline - time.monotonic()))
            if time.monotonic() >= feedback_deadline and ctl.held.intersection({"w", "s", "a", "d"}):
                held = sorted(ctl.held)
                await ctl.release()
                now = time.monotonic()
                self.straight_until = now + .35
                self.slow_until = now + 1.5
                self.game.ctx.log(f"第 {self.waypoint[0].index} 段驾驶反馈超过 0.40 秒，已松键 {held} 等待新帧")
            return await read
        finally:
            if not read.done():
                read.cancel()
                await asyncio.gather(read, return_exceptions=True)

    async def measure(self, *, reverse=False, relative_only=False):
        sample, resumed = await self.driving_feedback()
        if resumed:
            await self.relocalize()
            return None
        now = time.monotonic()
        if sample is None:
            return None
        for name, (x, y, w, h) in (("map", MINIMAP), ("speed", METER)):
            self.pixels[y:y+h, x:x+w] = sample.tile(name)
        band = cruiser_speed_band(self.pixels)
        kmh = dashboard_kmh(self.pixels, band)
        self.meter_kmh = kmh
        previous_speed = self.speed
        if kmh is not None:
            self.speed = float(kmh)
            self.peak = max(self.peak, kmh)
            self.last_speed = now
        elif now - self.last_speed > .65:
            self.speed = {"zero": 0., "1-9": 6., "10-19": 15., "20+": max(24., self.speed)}.get(band, self.speed)
        if kmh is not None or band != "unknown" or police_driver_meter(self.pixels):
            self.last_hud = now
            self.meter_relocalized = False
        if now - self.last_hud > 2.:
            await self.game.browser.input.release()
            hits = await self.game.texts(NOTICE_REGION, fresh=True)
            try:
                await stop_if_account_in_use(self.game, hits)
            except TaskError as error:
                error.details.update(position=self.position, scene=await self.game.capture_evidence(
                    f"camp_forced_logout_{time.time_ns()}", fresh=False, required=True))
                raise
            # Passing foliage can obscure the translucent digits while the exit
            # and brake controls remain visible on the right of the same frame.
            if not self.meter_relocalized:
                for attempt in range(2):
                    if attempt:
                        await asyncio.sleep(.25)
                    pixels = reference(await self.game.frame(fresh=True))
                    panel = cruiser_speed_band(pixels)
                    if (panel != "unknown" or dashboard_kmh(pixels, panel) is not None
                            or police_driver_meter(pixels) or camp_driver_controls(await self.game.texts(DRIVE_HELP_ROI, fresh=False))):
                        self.game.ctx.log("已在新画面确认驾驶位，停车校准后接回当前路段")
                        await self.relocalize()
                        self.meter_relocalized = True
                        return None
            evidence = await self.game.capture_evidence(f"camp_driver_hud_lost_{time.time_ns()}", fresh=False, required=True)
            raise TaskError("overworld_v2_driver_hud_lost", "营内未能恢复驾驶仪表", details={"position": self.position, "evidence": evidence})
        dt = min(1.2, now - self.previous)
        yaw = arrow(self.pixels, VEHICLE_CENTER, refine_north=True)
        heading = None if yaw is None else math.degrees(yaw) % 360.
        change = self.observe_heading(heading, dt, now)
        if (self.guarded_steering()
                and (abs(change) >= 50. or self.speed - previous_speed >= 20.)):
            self.game.ctx.log(f"第 {self.waypoint[0].index} 段仪表 {previous_speed:.0f}→{self.speed:.0f} km/h，"
                              f"分档 {band}，模板 {kmh}，转向 {change:.0f}°，"
                              f"实际采样间隔 {now - self.previous:.2f} 秒，按键 {sorted(self.game.browser.input.held)}")
        self.yaw_rate = .5 * self.yaw_rate + .5 * change / max(.08, dt)
        radians = math.radians(self.heading - .5 * change + (180. if reverse else 0.))
        # At these narrow turns a biased road match concealed up to .012
        # of drift. Limit dead reckoning to the short approaches immediately
        # after the stopped map checks, then resume normal road matching.
        anchored = bool(self.waypoint and bridge_anchor(*self.waypoint, self.travel))
        if not anchored and not reverse and self.waypoint:
            leg, index = self.waypoint
            if leg.index == 17:
                # The two inclines use different guides. On the south slab
                # a westward snap of .010 hid the wheels riding the edge.
                anchored = self.travel < .150 and leg.points[index] in (
                    CAMP_SOUTH_ROCK_EXIT, *CAMP_SOUTH_RAMP_BEND, *CAMP_SOUTH_RAMP_STRAIGHT)
            else:
                anchored = any(start <= index <= end and self.travel < limit
                               for start, end, limit in ROAD_ANCHORS.get(leg.index, ()))
        speed = .5 * (previous_speed + self.speed) if anchored else self.speed
        forward = speed * CAMP_UNITS_PER_KMH_SECOND * dt
        dx, dy = forward * math.sin(radians), -forward * math.cos(radians)
        gray = vehicle_minimap_gray(self.pixels)
        if not anchored and self.gray is not None and forward > .0004:
            motion = vehicle_minimap_step(self.gray, gray, patrol=True, allow_sparse=True, camp=True)
            if motion is not None:
                mx, my = motion
                along = mx * math.sin(radians) - my * math.cos(radians)
                if .3 * forward < along < 1.9 * forward and math.hypot(mx-dx, my-dy) < .005 + .6 * forward:
                    dx, dy = .4 * dx + .6 * mx, .4 * dy + .6 * my
        self.gray = gray
        self.previous = now
        pos = float(self.position[0] + dx), float(self.position[1] + dy)
        self.travel += math.hypot(dx, dy)
        # A road match can move the estimate by .011 even at zero speed.
        # Reverses start and finish on stopped maps. Count only relative
        # motion between them, including in bays and on unmapped shoulders.
        if not anchored and not reverse and not relative_only and now - self.last_road >= .8:
            self.last_road = now
            fix = _position_fix(self.pixels) if pos[1] > .76 else None
            if fix is None:
                fix = vehicle_minimap_fix(self.pixels, pos, radius=.060, allow_low_contrast=True, camp=True)
            if fix is not None and distance(fix, pos) < .040:
                pos = tuple(float(a + .28 * (b-a)) for a, b in zip(pos, fix))
            elif fix is not None and now - self.last_rejected >= 5. and getattr(self.game, "camp_drive_trace", None) is not None:
                self.last_rejected = now
                self.game.camp_drive_trace.append({"at": time.time(), "rejected_fix": fix, "position": pos,
                                                   "deviation": distance(fix, pos)})
        self.position = pos
        self.update_timing(dt, time.monotonic() - getattr(sample, "captured_at", now))
        return band

    async def relocalize(self):
        await self.game.browser.input.release()
        await _brake_to_rest(self.game, "Space")
        self.position, self.heading = await vehicle_map_fix(self.game)
        self.game.patrol_map_relocalizations += 1
        self.reset_clock()
        self.game.ctx.log(f"营内停车地图复核 {self.position[0]:.3f},{self.position[1]:.3f}，车头 {self.heading:.0f}°")

    async def wait_at_stop(self, leg, index, *, allow_reverse_correction=True):
        await self.game.browser.input.release()
        parked = await _brake_to_rest(self.game, "Space")
        started = time.monotonic()
        stop = {"leg": leg.index, "waypoint": index, "stopped_utc_epoch": time.time()}
        if leg.points[index] in CAMP_REVERSE_BAYS:
            stop["maneuver"] = "reverse"
        gray = vehicle_minimap_gray(parked)
        step = vehicle_minimap_step(self.gray, gray, patrol=True, allow_sparse=True, camp=True) if self.gray is not None else None
        if step is not None and math.hypot(*step) < .026:
            self.position = tuple(float(a + b) for a, b in zip(self.position, step))
        stop_labels = {CAMP_SOUTHEAST_BAY: "camp_southeast_reverse",
                       CAMP_NORTHEAST_BAY: "camp_northeast_reverse", CAMP_NORTHWEST_BAY: "camp_northwest_reverse",
                       CAMP_RAMP_CREST: "camp_ramp_crest",
                       CAMP_SOUTH_RAMP_CREST: "camp_south_ramp_crest"}
        prefix = stop_labels.get(leg.points[index]) or {
            # The western treeline is only .022 from the estimated road.
            (3, 8): "camp_west_road",
            # At the crates, a minimap error of .010 can put the front
            # right wheel against the drums instead of on the dirt.
            (4, 5): "camp_north_crates",
            # Check the position before the long run past the tower and raised platform.
            (4, 7): "camp_north_road",
            # Waiting for 5.3 to correct a .025 lateral error left the
            # car on the logs outside the downhill bend at (.572,.196).
            (4, 12): "camp_north_hairpin",
            # Chained minimap estimates placed the car .012 east of
            # the lane at the fence, then south of the shallow crossing.
            (7, 6): "camp_west_fence", (7, 13): "camp_shallows",
            (9, 2): "camp_bridge_stop", (11, 2): "camp_bridge_stop",
            (10, 1): "camp_east_drums",
            # At the south entrance, a .009 underestimate of easting
            # placed the nose against the low barrier beside the right fence.
            (12, 8): "camp_south_turn",
            (13, 2): "camp_south_entrance",
            (14, 2): "camp_northbound_lane",
        }.get((leg.index, index))
        if prefix:
            # Read the map during the stationary pause already visible in the demonstration.
            label = f"{prefix}_{leg.index}_{time.time_ns()}"
            stop["evidence"] = await self.game.capture_evidence(label, fresh=False)
            self.position, self.heading = await vehicle_map_fix(self.game)
            self.game.patrol_map_relocalizations += 1
            stop["map_evidence"] = await self.game.capture_evidence(label+"_map", frame=self.game.last_parked_world_map[2])
            stop["map_pose"] = {"position": self.position, "heading": self.heading}
            if leg.points[index] == CAMP_NORTHEAST_BRIDGE_STOP:
                if not northeast_parked_on_lane(self.position, self.heading):
                    if allow_reverse_correction and bridge_adjustment(self.position, self.heading, entrance=True):
                        self.reset_clock()
                        return False
                    await fail_parked_leg(self, leg, index, "东北斜桥入口停车复核未对正桥面",
                                          code="overworld_v2_bridge_off_deck")
            if leg.points[index] in BAY_LANES:
                lane = BAY_LANES[leg.points[index]]
                aim, remaining, lateral, yaw, projected = lane.departure(self.position, self.heading)
                stop["exit"] = dict(axis=lane.axis, aim=aim, remaining=remaining, lateral=lateral,
                                    yaw=yaw, projected=projected)
                self.game.ctx.log(f"倒车区 {leg.index}.{index}，车位 {self.position[0]:.4f},{self.position[1]:.4f}，"
                                  f"车头 {self.heading:.1f}°，路轴 {lane.axis:.1f}°，横偏 {lateral:.4f}，"
                                  f"出口投影 {projected:.4f}，目标 {aim:.1f}°")
                if (remaining <= 0. or abs(lateral) > .025 or abs(yaw) > 65.
                        or (leg.points[index] == CAMP_NORTHEAST_BAY and northeast_reverse_needs_runup(self.position, self.heading))):
                    if allow_reverse_correction:
                        self.reset_clock()
                        return False
                    await fail_parked_leg(self, leg, index, "倒车区停车复核未确认出库空间")
                error = distance(self.position, leg.points[index])
                stop["position_error"] = error
                stop["nearby_stop"] = error > REVERSE_STOP_RADIUS
                if error > REVERSE_STOP_TOLERANCE:
                    self.game.ctx.log(f"倒车停点 {leg.index}.{index} 偏差 {error:.3f}，按实测车位继续")
            if leg.index == 11:
                deck = segment_progress(self.position, SOUTHEAST_BRIDGE_ENTRY, SOUTHEAST_BRIDGE_EXIT)
                if not 0. < deck["t_raw"] < 1. or deck["deviation"] > .011:
                    raise TaskError("overworld_v2_bridge_off_deck", "东南横桥停点的实测车位在桥面之外",
                                    details={**stop, "position": self.position, "leg_index": leg.index,
                                             "waypoint_index": index})
        else:
            fix = vehicle_minimap_fix(parked, self.position, radius=.06, allow_low_contrast=True, camp=True)
            if fix is not None and distance(self.position, fix) <= .020:
                self.position = tuple(.5 * (a+b) for a, b in zip(self.position, fix))
            elif self.travel > .46:
                self.position, self.heading = await vehicle_map_fix(self.game)
                self.game.patrol_map_relocalizations += 1
        site = "倒车点附近停留" if stop.get("nearby_stop") else "示范停点"
        self.game.ctx.log(f"{site} {leg.index}.{index}，停稳等 {WAIT_SECONDS:.0f} 秒")
        await asyncio.sleep(max(0., WAIT_SECONDS - (time.monotonic() - started)))
        self.game.camp_waits.append({**stop, "position": self.position,
                                     "stationary_seconds": round(time.monotonic() - started, 2)})
        self.reset_clock()
        if (leg.index, index) in ((4, 5), (7, 6), (7, 13), (13, 2), (14, 2)):
            # Use the measured stop for the first steering correction. The
            # stationary minimap can still show the same biased road match.
            self.last_road = self.previous

    async def keys(self, aim, desired, *, reverse=False):
        ctl = self.game.browser.input
        keys = set()
        gas = "s" if reverse else "w"
        now = time.monotonic()
        slow = not reverse and now < self.slow_until
        # At 22 km/h Space + D preceded a 22° yaw toward the water.
        # Coast on narrow bridges and reserve braking for stationary
        # checks with steering released.
        on_se_bridge = bool(self.waypoint and self.waypoint[0].index == 11)
        on_narrow_bridge = self.on_narrow_bridge()
        apron = bool(self.waypoint and self.waypoint[0].index == 9 and self.waypoint[1] == 2)
        precision = not reverse and (apron or on_narrow_bridge or slow)
        lag = min(.55, .22 + self.frame_age + self.period / 2) if precision else .19
        error = angle_diff_deg(aim, self.heading + min(14., max(-14., lag * self.yaw_rate)))
        guarded = self.guarded_steering() and (self.waypoint[0].index != 10 or self.waypoint[1] >= 2)
        if apron:
            desired = min(desired, 8. if slow else 10.)
        if on_se_bridge:
            desired = min(desired, 8. if slow or reverse else 10.)
        if slow:
            desired = min(desired, 20.)
        deadband = 2.5 if on_narrow_bridge and not reverse else 4.
        side = ("d" if (error > 0) != reverse else "a") if abs(error) > deadband else None
        if side:
            seconds = _turn_seconds(error, self.speed)
            if precision:
                # Reserve time for the cloud steering to unwind. A 14°
                # trim at 18 km/h used to allow over a second of lock.
                rate = max(35., 2.5 * self.speed, abs(self.yaw_rate))
                cap = .38 if slow else .52
                if apron and abs(error) > 28. and self.speed < 12.:
                    # From rest the wheels take time to turn. Allow the
                    # initial arc only while fresh observations still show
                    # a large error. The .40 s feedback deadline still applies.
                    cap = .62 if slow else 1.
                seconds = max(.13, min(cap, .75 * abs(error) / rate))
            if side != self.turn_key or side not in ctl.held:
                self.turn_until = now + seconds
            elif precision:
                self.turn_until = min(self.turn_until, now + seconds)
        if precision and side and now >= self.turn_until:
            self.straight_until = now + (.22 if apron or on_narrow_bridge else .45)
            self.turn_limits += 1
        self.turn_key = side if not reverse else None
        if side:
            keys.add(side)
        coast = self.impact.coasting(now, self.meter_kmh, braking=reverse or "Space" in ctl.held)
        if self.speed < desired or (not guarded and gas in ctl.held and self.speed < desired + 2.):
            if reverse or not coast:
                keys.add(gas)
        elif self.speed > desired + (4. if apron else 7.) and not on_narrow_bridge:
            if guarded or slow:
                # At 10.4/5 a delayed turn under braking sent the nose
                # around the rock island and back north up the wrong fork.
                keys.clear()
            keys.add("Space")
        if (guarded or slow) and not reverse and abs(error) > 60. and self.speed >= 7.:
            keys.discard("w")
        # A correction that hasn't appeared on screen yet can still take
        # effect. Allow braking, but don't accelerate or turn again immediately.
        if not reverse and now < self.straight_until:
            crawl = "w" in ctl.held and self.keep_throttle_on_trim()
            keys.intersection_update({"Space", "w"} if crawl else {"Space"})
        changes = keys.symmetric_difference(ctl.held)
        for key in sorted(ctl.held - keys):
            await ctl.key_up(key)
        for key in sorted(keys - ctl.held):
            await ctl.key_down(key)
        return len(changes)


async def back_to_clearance(car, nose_heading, axis, *, stop_at=None, seconds=None, rock=False):
    # Short taps moved only .002 on the stopped world map. Free the front
    # wheels by backing far enough to steer from the open dirt road again.
    start = car.position[axis]
    clear_at = start - .025 if stop_at is None else stop_at
    direction = 1. if clear_at > start else -1.
    deadline = time.monotonic() + (seconds if seconds is not None else min(8., 1.5 + abs(clear_at - start) * 80.))
    steering = iter((30., 30., 30., -30., -30., -30.))
    try:
        while time.monotonic() < deadline:
            remaining = direction * (clear_at - car.position[axis])
            if remaining <= car.advance:
                break
            if rock and car.speed >= 2.:
                rock = False
            aim = nose_heading + next(steering, 0.) if rock else nose_heading
            await car.keys(aim, min(16., max(8., remaining * 650.)), reverse=True)
            await asyncio.sleep(.13)
            await car.measure(reverse=True)
    finally:
        await car.game.browser.input.release()
    await car.relocalize()


async def back_to_east_apron(car, used, limit):
    """Re-enter from the east bank only after a stopped map confirms usable road."""
    def can_reverse_east():
        return abs(angle_diff_deg(car.heading, SOUTHEAST_BRIDGE_AXIS)) < 90.

    rejoined = False
    stationary = 0
    bend = (EAST_BANK_BRIDGE_TURN, EAST_BANK_GUIDE, SOUTHEAST_BRIDGE_APPROACH)
    staging_x = SOUTHEAST_BRIDGE_APPROACH[0] + .010
    while used < limit:
        # Leave turning room on the east bank. A later attempt may start there
        # but still need a little more room to correct its lateral position.
        east = max(staging_x, car.position[0] + .012)
        east = min(east, EAST_BANK_BRIDGE_TURN[0] - .010)
        forward = car.position[0] >= east
        # At the east limit a west-facing car on the original bend can
        # rejoin it once. A spun car must not reverse back into the rail.
        if not can_reverse_east() or forward and (
            rejoined or distance(car.position, EAST_BANK_BRIDGE_TURN) > TURN_CHECK_RADIUS
            or abs(angle_diff_deg(car.heading, SOUTHEAST_BRIDGE_AXIS)) > 35.
            or abs(angle_diff_deg(bearing_deg(car.position, EAST_BANK_GUIDE), car.heading)) >= 90.
        ):
            car.game.ctx.log("东南桥口已无向东倒车空间，保留本次停车地图")
            break
        used += 1
        before = car.position
        action = "前进接回东岸弯道" if forward else "沿桥向倒回东岸"
        car.game.ctx.log(f"东南桥口调位 {used}/{limit}，{action}，停车核对上桥位置")
        try:
            if forward:
                rejoined = True
                deadline = time.monotonic() + 6.
                while car.position[0] > staging_x + car.advance and time.monotonic() < deadline:
                    aim = southeast_bridge_course(car.position)
                    if car.position[1] < EAST_BANK_GUIDE[1] and not passed_bend(car.position, *bend, .016):
                        aim = bearing_deg(car.position, driving_target(car.position, bend, 1, .029 + car.advance))
                    await car.keys(aim, 10.)
                    await asyncio.sleep(CONTROL_PERIOD)
                    await car.measure()
            else:
                deadline = time.monotonic() + min(8., 2. + .9 * used + (east - car.position[0]) * 95.)
                while car.position[0] < east and can_reverse_east() and time.monotonic() < deadline:
                    await car.keys(southeast_bridge_course(car.position, reverse=True), 10., reverse=True)
                    await asyncio.sleep(CONTROL_PERIOD)
                    await car.measure(reverse=True)
        finally:
            await car.game.browser.input.release()
        await car.relocalize()
        along, lateral, yaw, _ = southeast_line(car.position, car.heading)
        if along <= -.016 and abs(lateral) <= .014 and abs(yaw) <= 35.:
            car.game.ctx.log("停车地图已确认回到东岸，有足够距离对正桥面")
            return used
        stationary = stationary + 1 if distance(before, car.position) < .002 else 0
        if stationary >= 2:
            car.game.ctx.log("东南桥口连续两次调位无位移，车体可能骑上护栏或受卡，停止空转并保留停车地图")
            break
    label = f"camp_bridge_entry_blocked_{time.time_ns()}"
    parked_map = car.game.last_parked_world_map[2]
    scene = await car.game.capture_evidence(label, fresh=True, required=True)
    map_scene = await car.game.capture_evidence(label+"_map", frame=parked_map, required=True)
    raise TaskError("overworld_v2_route_blocked", "东南横桥东端受阻，停车地图未确认倒回东岸",
                    details={"position": car.position, "map_pose": {"position": car.position, "heading": car.heading},
                             "evidence": scene, "map_evidence": map_scene})


def wheel_release_turn(leg, index, point, heading):
    """One short forward turn towards a verified straight, never onto a bridge or bay."""
    start, end = leg.points[index-1:index+1]
    if (leg.terrain == "water_crossing" or leg.index in (9, 11)
            or start in BRIDGE_POINTS or end in BRIDGE_POINTS or start in BAY_LANES or end in BAY_LANES
            or end in (EAST_BANK_BRIDGE_TURN, EAST_BANK_GUIDE, SOUTHEAST_BRIDGE_APPROACH)):
        return None
    if end == CAMP_SOUTH_RAMP_CREST:
        start = CAMP_SOUTH_RAMP_STRAIGHT[0]
    along, offset, yaw, _ = _bridge_line(point, heading, start, end)
    # Allow room for the nudge and braking before the next corner.
    front = offset + .010 * math.sin(math.radians(yaw))
    if (0. <= along <= distance(start, end) - .010 and abs(yaw) <= 25.
            and max(abs(offset), abs(front)) <= .015):
        if end == CAMP_SOUTH_RAMP_CREST:
            front = point[0] + .010 * math.sin(math.radians(heading)) - south_ramp_lane_x(point[1])
        return -math.copysign(20., front)
    return None


async def reverse_past_obstacle(car, target, used, limit, strikes, *, south_rock=False, minimum_clearance=0.):
    """Measure reverse travel on the stopped map before putting power forward again."""
    origin = car.position
    nose = car.heading
    angle = math.radians(nose)
    forward = (math.sin(angle), -math.cos(angle))
    axis = 0 if abs(forward[0]) >= abs(forward[1]) else 1
    first_attempt = used
    stationary = 0
    rocked = False
    release_turn = None
    waypoint = getattr(car, "waypoint", None)
    # Increase the clearance only on a new collision. A short reverse can
    # need more time, but it must not move the goalposts while backing up.
    level = min(strikes - 1 + int(south_rock), len(CAMP_REVERSE_DISTANCES) - 1)
    clearance = max(minimum_clearance, CAMP_REVERSE_DISTANCES[level])
    runup = south_ramp_retreat(origin, nose) if target in CAMP_SOUTH_RAMP_STRAIGHT else 0.
    extend = runup > clearance
    clearance = max(clearance, runup)
    stop_at = origin[axis] - forward[axis] * clearance
    while True:
        attempt = strikes + used - first_attempt
        seconds = CAMP_REVERSE_SECONDS[min(attempt - 1, len(CAMP_REVERSE_SECONDS) - 1)]
        if extend:
            seconds = max(seconds, min(3.5, 1.5 + 80. * abs(stop_at - car.position[axis])))
        aim = nose
        if release_turn is not None:
            # Guide the rear back into the lane after swinging the nose in.
            aim -= release_turn
        elif not south_rock and ((used == first_attempt + 1 and (not extend or stationary))
                                 or (rocked and stationary)):
            turn = angle_diff_deg(nose, bearing_deg(origin, target))
            steer = math.copysign(min(18., max(10., abs(turn))), turn)
            aim += -steer if rocked and stationary % 2 else steer
        # A short initial retreat can be followed by two stationary attempts.
        # Compare adjacent stops, keeping the original clearance target.
        rock = stationary == 2 and not rocked and not south_rock
        if rock:
            is_northeast_turn = (waypoint and getattr(waypoint[0], "index", None) == 14
                                 and waypoint[1] >= 5)
            if is_northeast_turn:
                if await rejoin_northeast_staging_after_stall(car):
                    return used, attempt
                leg, index = waypoint
                await fail_parked_leg(car, leg, index, "中央东北角零速调位未确认回到安全路段")
            rocked = True
            car.game.ctx.log("连续两次倒车无位移，本次倒挡短摆左右方向，移动后回正")
        previous = car.position
        # Spend an existing attempt on a change of gear only if one more
        # reverse remains. Never count the nudge itself as clearance.
        nudge = None
        if rocked and stationary == 3 and used < limit and waypoint and (clearance <= .017 or extend):
            nudge = wheel_release_turn(*waypoint, car.position, car.heading)
        if nudge is not None:
            release_turn = nudge
            aim = car.heading + nudge
            mode = "换向前移"
            await pull_forward_from_reverse(car, aim, travel=.004, seconds=1., nudge=True)
        else:
            mode = "摆轮倒车" if rock else "转向倒车" if aim != nose else "直倒"
            await back_to_clearance(car, aim, axis, stop_at=stop_at, seconds=seconds, rock=rock)
        moved = distance(previous, car.position)
        stationary = stationary + 1 if moved < .003 else 0
        backed = sum((start - end) * direction for start, end, direction in zip(origin, car.position, forward))
        car.game.ctx.log(f"{mode}，停车地图确认实退 {backed:.3f}，本次目标 {clearance:.3f}，尝试 {used}/{limit}")
        trace = getattr(car.game, "camp_drive_trace", None)
        if trace is not None and waypoint:
            trace.append(dict(at=time.time(), leg=waypoint[0].index, waypoint=waypoint[1], recovery=mode,
                              attempt=used, start=previous, aim=aim, position=car.position, heading=car.heading,
                              backed=backed, clearance=clearance))
        if release_turn is not None:
            leg, index = waypoint
            road = leg.points[max(0, index - 2):index+1]
            if ((nudge is not None and moved > .010) or path_progress(car.position, road)["deviation"] > .016
                    or abs(angle_diff_deg(car.heading, nose)) > 35.):
                await fail_parked_leg(car, leg, index, "换向脱困后停车地图未确认仍在原车道")
        # After a forward move require the full net clearance from the
        # original contact. Only a normal retreat uses map quantization slack.
        required = clearance if release_turn is not None else clearance - .003
        on_dirt = not extend or car.position[1] >= SOUTH_RAMP_DIRT_Y
        if nudge is None and backed >= required and on_dirt:
            return used, attempt
        # A diagonal skid can cross the single-axis stop without clearing
        # the obstacle along the original nose. Only the steering guide
        # moves. The parked-map projection and clearance above stay fixed.
        if (stop_at - car.position[axis]) * forward[axis] >= 0.:
            stop_at = car.position[axis] - forward[axis] * min(clearance, clearance - backed)
        if (rock and stationary >= 3 and waypoint and waypoint[0].index == 6
                and distance(origin, car.position) < .003
                and wheel_release_turn(*waypoint, car.position, car.heading) is None):
            # A rolled car at 6.13 reported 123° on the map. With no
            # movement and no safe line for a gear change, stop here.
            leg, index = car.waypoint
            await fail_parked_leg(car, leg, index, "连续倒车和左右摆动后，停车地图仍未确认位移")
        if used >= limit:
            leg, index = car.waypoint
            await fail_parked_leg(car, leg, index, "停车地图未确认退够转向距离")
        used += 1


async def back_onto_north_road(car, points, first, last, used, retries):
    """Back off the inside shoulder and confirm clearance on the stopped map."""
    road = points[first-1:last+1]
    start = car.position
    location = path_progress(start, road)
    stationary = 0
    for attempt in range(used + 1, retries + 1):
        here = car.position
        a, b = road[location["segment_index"]:location["segment_index"]+2]
        offset = location["deviation"]
        if offset > NORTH_RETURN_LANE_RADIUS:
            lane = segment_progress(here, a, b)["closest"]
            nose = (bearing_deg(here, lane) + 180.) % 360.
        else:
            nose = bearing_deg(a, b)
        # Pull the wheels free before steering when the rear already points
        # towards the road. Further attempts use the freshly measured approach.
        if attempt == 1 and abs(angle_diff_deg(nose, car.heading)) < 50.:
            nose = car.heading
        rear = math.radians(nose + 180.)
        retreat = min(.045, max(.025, offset - .012))
        step = (retreat * math.sin(rear), -retreat * math.cos(rear))
        axis = 0 if abs(step[0]) > abs(step[1]) else 1
        seconds = NORTH_RETURN_REVERSE_SECONDS[min(attempt, len(NORTH_RETURN_REVERSE_SECONDS)) - 1]
        rock = stationary == 2
        car.game.ctx.log(f"北路脱困 {attempt}/{retries}，低速倒车最多 {seconds:.1f} 秒")
        await back_to_clearance(car, nose, axis, stop_at=here[axis] + step[axis], seconds=seconds, rock=rock)

        location = path_progress(car.position, road)
        moved = distance(here, car.position)
        car.game.ctx.log(f"北路脱困 {attempt}/{retries}，停车实测位移 {moved:.3f}，离路心 {location['deviation']:.3f}")
        if location["deviation"] <= NORTH_RETURN_LANE_RADIUS and distance(start, car.position) >= .015:
            return first + location["segment_index"], attempt
        stationary = stationary + 1 if moved < .003 else 0
        # A sideways car at (.563,.197) repeated S+D five times. With
        # no measured movement, do not drive further across the shoulder.
        if stationary >= 2 and distance(start, car.position) < .003:
            if rock or abs(angle_diff_deg(car.heading, bearing_deg(a, b))) > 75.:
                await fail_parked_leg(car, *car.waypoint, "北路连续倒车无位移，停车地图未确认可安全接回")
    return None, retries


async def pull_forward_from_reverse(car, aim, *, travel, seconds, nudge=False):
    start = car.position
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline and distance(car.position, start) < travel:
            await car.keys(aim, 6. if nudge else 13.)
            await asyncio.sleep(CONTROL_PERIOD)
            if not nudge:
                await car.measure()
            elif await car.measure(relative_only=True) in (None, "unknown"):
                break
    finally:
        await car.game.browser.input.release()
    await car.relocalize()


async def rejoin_northeast_staging_after_stall(car):
    """Use a measured forward change of direction when the northeast turn is pinned.

    The central northeast bend has a short, recorded dirt approach before the
    final pivot. Repeating reverse input from a zero-speed pose can leave the
    same wheel against the verge, so move toward that approach only after a
    fresh stopped-map pair proves that the reverse made no progress. A route
    index is returned through the car object only when the final map is close
    to the recorded staging point.
    """
    waypoint = getattr(car, "waypoint", None)
    if not waypoint:
        return False
    leg, index = waypoint
    if getattr(leg, "index", None) != 14 or index < 5:
        return False
    # For the observed waypoint 7 this is point 5, (.6165, .443), the last
    # approach point before the short westward bend. Earlier entry points use
    # the same two-point retreat without crossing the obstacle.
    staging_index = max(1, index - 2)
    staging = leg.points[staging_index]
    start = car.position
    control = getattr(getattr(car.game, "browser", None), "input", None)
    if control is None:
        return False
    await control.release()
    await _brake_to_rest(car.game, "Space")
    base_aim = bearing_deg(start, staging)
    # The first heading follows the measured staging point. One bounded
    # alternate turn is enough to distinguish a pinned wheel from a stale map.
    for attempt, offset in enumerate((0., 28.), 1):
        aim = (base_aim + offset) % 360.
        car.game.ctx.log(f"中央东北角零速无位移，释放后前进调位 {attempt}/2，目标路段 {staging_index}")
        before = car.position
        await pull_forward_from_reverse(car, aim, travel=.018, seconds=4.)
        moved = distance(before, car.position)
        location = path_progress(car.position, leg.points)
        if (moved >= .010 and distance(car.position, staging) <= .024
                and location["deviation"] <= .016):
            car._camp_route_rejoin_index = staging_index + 1
            car._camp_route_rejoin_attempts = attempt
            car.game.ctx.log(f"中央东北角已从安全回退点接回，停车地图位移 {moved:.3f}")
            return True
        car.game.ctx.log(f"中央东北角前进调位 {attempt}/2 未确认位移 {moved:.3f}，保留停车地图")
    car._camp_route_rejoin_attempts = 2
    return False


async def rejoin_route_axis_after_map_fix(car, leg, axis_radius):
    """Use one bounded forward correction when a handoff map lands beside its road."""
    location = path_progress(car.position, leg.points)
    if location["deviation"] <= axis_radius or location["segment_index"] != len(leg.points) - 2:
        return False
    segment = location["segment_index"]
    closest = segment_progress(car.position, leg.points[segment], leg.points[segment + 1])["closest"]
    gap = distance(car.position, closest)
    if not .006 <= gap <= .030:
        return False
    aim = bearing_deg(car.position, closest)
    car.game.ctx.log(f"营内段交接偏离路轴 {location['deviation']:.3f}，前进回到路心后复核")
    await pull_forward_from_reverse(car, aim, travel=min(.020, gap), seconds=4.)
    fixed = path_progress(car.position, leg.points)
    if fixed["deviation"] > axis_radius:
        car.game.ctx.log(f"营内段交接前进后仍偏离路轴 {fixed['deviation']:.3f}")
        return False
    car.game.ctx.log(f"营内段交接已回到路轴，偏差 {fixed['deviation']:.3f}")
    return True


def recent_route_rejoin_index(point, waypoints, index, resume_floor, *, max_deviation=.055):
    """Return a nearby route waypoint after a stopped map moved behind a handoff.

    A parking-map fix can land on the last two road segments even though the
    live minimap had already crossed the stop. Only a short route window is
    considered, and the current target must already be outside its own lane.
    This keeps a genuine off-road pose from being hidden by a broad reroute.
    """
    if index <= 0 or resume_floor > index or index >= len(waypoints):
        return None
    current = segment_progress(point, waypoints[index - 1], waypoints[index])
    if current["deviation"] <= .075:
        return None
    # Include the two segments immediately before the last confirmed stop.
    # When the map moved behind that stop, allow the next waypoint after the
    # nearest segment. Earlier confirmed stops remain the lower bound.
    start = max(0, min(index - 1, resume_floor - 3))
    local = waypoints[start:index + 1]
    if len(local) < 2:
        return None
    progress = path_progress(point, local)
    if progress["deviation"] > max_deviation:
        return None
    candidate = start + progress["segment_index"] + 1
    lower_bound = resume_floor if resume_floor < index else start + 1
    if lower_bound <= candidate < index:
        return candidate
    return None


async def return_to_northeast_runup(car):
    # Rejoin the exit lane before reversing. At x=.633 the car was still
    # facing 233 degrees, so immediately backing up sent it into the wall.
    lane = BAY_LANES[CAMP_NORTHEAST_BAY]
    midpoint = distance(lane.stop, lane.mouth) / 2
    deadline = time.monotonic() + min(13., 3. + 95. * distance(car.position, lane.mouth))
    try:
        while time.monotonic() < deadline:
            aim, remaining, lateral, yaw, _ = lane.departure(car.position, car.heading)
            if remaining <= lane.clearance + car.advance:
                break
            if remaining <= midpoint and abs(lateral) <= .010 and abs(yaw) <= 22.:
                break
            await car.keys(aim, 11.)
            await asyncio.sleep(.13)
            await car.measure()
    finally:
        await car.game.browser.input.release()
    await car.relocalize()


async def drive_leg(car, leg, following, first, final, retries):
    game = car.game
    samples = Counter()
    events = []
    points = leg.points + following
    index = first
    resume_floor = first
    changes = recoveries = 0
    last_generic_block = None
    same_spot_strikes = 0
    turn_checked = ramp_runup_used = False
    cleared_ramp_barrel = False
    cleared_south_entry_rock = False
    reverse_corrected = False
    backed_off_red_wall = False
    red_lane_checked = False
    south_corner_checked = False
    backed_off_northwest_sign = False
    departure = BAY_LANES.get(leg.points[0])
    parking_checks = 0
    backed_off_southwest_barracks = False
    bypassed_north_rock = False
    south_ramp = CAMP_SOUTH_RAMP_CREST in leg.points
    north_return = leg.index == 5 and leg.terrain == "road"
    north_checked = False
    west_tower_checked = False
    ridge_checked = False
    east_lane_checked = False
    east_reverse_rejoined = False
    bridge_checked = False
    last_northeast_bridge_fix = None
    last_deck_point = None
    bridge_corrections = 0
    handoff_fix_used = False
    parked_map_handoff = None
    active_since = last_progress = last_log = time.monotonic()
    progress_at = car.position

    async def recover_southeast():
        nonlocal recoveries, index, resume_floor
        # Only call with a stopped map. A missed drum stop on the west half
        # must never send the car all the way back across the bridge.
        along, _, _, _ = southeast_line(car.position, car.heading)
        if along >= SOUTHEAST_EXIT_RECOVERY:
            recoveries = await realign_southeast_exit(car, leg, index, recoveries, retries)
        else:
            recoveries = await back_to_east_apron(car, recoveries, retries)
            events.clear()
            index = resume_floor = 1

    while index < len(leg.points):
        car.waypoint = (leg, index)
        target = points[index]
        backing = target in BAY_LANES
        pivot = index+1 < len(leg.points) and points[index+1] in CAMP_REVERSE_BAYS
        previous = car.previous
        await asyncio.sleep(max(.03, CONTROL_PERIOD - (time.monotonic() - previous)))
        band = await car.measure(reverse=backing)
        if band is None:
            # Both video and meter recovery reset the clock after the parked
            # fix. A dropped sample leaves it unchanged and still costs time.
            if car.previous != previous:
                progress_at = car.position
                active_since = last_progress = time.monotonic()
            continue
        now = time.monotonic()
        point = car.position
        # Waiting for a frame per guide held right for .78 s through a
        # left turn. Consume only through points at these two bends,
        # never a stop, a map check or the crest.
        while ((ridge_checked and index <= 2 or south_ramp and (
                    target in CAMP_SOUTH_RAMP_BEND or target == CAMP_SOUTH_RAMP_STRAIGHT[0]))
               and index + 1 < len(leg.points)
               and passed_bend(point, points[index-1], target, points[index+1], .008)):
            index += 1
            car.waypoint = (leg, index)
            target = points[index]
            active_since = last_progress = now
            progress_at = point
        next_point = points[index+1] if index+1 < len(points) else None
        ramp_turn = target == CAMP_RAMP_TURN
        east_apron = leg.index == 10 and target == SOUTHEAST_BRIDGE_APPROACH
        bridge_entry = target == SOUTHEAST_BRIDGE_ENTRY
        southeast_deck = leg.index == 11 and index <= 3
        northeast_deck = leg.index == 9 and target in NORTHEAST_BRIDGE_DECK
        exit_point = None if pivot or backing or ramp_turn or southeast_deck else next_point
        terminal = final and index == len(leg.points)-1
        central_parking = terminal and leg.index == 17
        wait = target in (CAMP_RAMP_CREST, CAMP_SOUTH_RAMP_CREST) or (leg.index, index) in WAIT_POINTS or backing
        narrow = leg.terrain == "courtyard" or target in BRIDGE_POINTS
        east_turn = leg.index == 10 and index >= 5
        northeast_entry = (leg.index == 8 and index >= 4) or (leg.index == 9 and index <= 2)
        northeast_apron = leg.index == 9 and index == 1
        south_entry = leg.index == 12 and index >= 6
        ramp = leg.index == 17 and not south_ramp and target[0] <= CAMP_RAMP_CREST[0]
        south_bend = south_ramp and target in CAMP_SOUTH_RAMP_BEND
        south_climb = south_ramp and target in CAMP_SOUTH_RAMP_STRAIGHT
        rock_turn = south_ramp and target in (CAMP_SOUTH_ROCK_OUTSIDE, CAMP_SOUTH_ROCK_EXIT)
        stone_corner = leg.index == 14 and index >= 3
        exiting = departure is not None and index <= departure.last_index
        northwest_turn = leg.index == 15 and target[0] <= CAMP_NORTHWEST_APPROACH[0]
        red_wall_turn = leg.index == 13 and 3 <= index <= 7
        west_fence = leg.index == 16
        southwest_rock = leg.index == 2 and index <= 3
        # Hold the exit line past the crates. Looking through 3.2 towards
        # the northbound road cuts the inside rock at (.097, .730).
        southwest_exit = (leg.index == 2 and index >= len(leg.points)-2) or (leg.index == 3 and index <= 2)
        southwest_barracks = leg.index == 2 and 4 <= index < len(leg.points)-1
        # Both forks need the short sightline. Looking past the first split
        # turns right across the sign before the wheels clear the grass.
        southwest_fork = leg.index == 1 and (2 <= index <= 3 or index >= len(leg.points)-2)
        north_bend = north_return and index >= 3
        ridge_bend = leg.index == 6 and index <= 9
        radius = .016 if narrow or wait else .021
        if terminal or southwest_exit:
            radius = .012
        if east_turn:
            # Once the stopped map has located the bend, the guides are
            # through points. Keep the tighter stop on the actual apron.
            radius = .016 if turn_checked and not east_apron else .008
        if bridge_entry or northeast_entry or ramp or south_bend or south_climb or stone_corner or exiting or red_wall_turn or west_fence or ridge_bend or pivot or backing:
            radius = .008
        if northeast_apron:
            # The leg-end capture and coast from x=.801 at 19 km/h
            # produced a stopped map at x=.843, past the turn.
            radius = .035
        if northwest_turn:
            radius = .006
        northwest_stop = target == CAMP_NORTHWEST_BAY
        if northwest_stop and reverse_corrected:
            # Leave a little room for braking. The stopped world map still
            # decides whether the original demonstration point was reached.
            radius = REVERSE_STOP_RADIUS - .002
        if southwest_rock or southwest_barracks:
            radius = .007
        if north_bend:
            radius = .012
        # The last guide on the straight deck is a through point. Chasing
        # the drum stop's tighter radius can carry us past the west bank.
        if southeast_deck and (bridge_entry or wait):
            radius = .007
        if rock_turn:
            radius = .006
        if south_entry and index >= 7:
            radius = .007
        if central_parking:
            radius = CENTRAL_PARKING_RADIUS
        stopping = wait or pivot or terminal or northeast_apron or ramp_turn or east_apron
        if stopping and not central_parking:
            radius += car.advance
        if leg.index == 3 and index == 6 and not west_tower_checked:
            # The last two tower exits showed a .015–.020 westward error
            # only after 3.8. Anchor before crossing the grass at 3.6.
            await car.relocalize()
            west_tower_checked = True
            x, y = car.position
            if .026 <= x <= .088 and .582 <= y < leg.points[6][1]:
                index = 7
            game.ctx.log(f"西侧瞭望塔前已停车复核，接回 3.{index}")
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        if ridge_bend and index == 1 and not ridge_checked:
            # The long westbound leg accumulates enough drift to put both
            # right wheels on the hillside. Rejoin only this entrance bend.
            await car.relocalize()
            ridge_checked = True
            progress = path_progress(car.position, leg.points[:5])
            if progress["deviation"] <= NORTH_RETURN_LANE_RADIUS:
                index = progress["segment_index"] + 1
            car.last_road = car.previous
            game.ctx.log(f"西侧内环下坡前已核对车位，接回第 {leg.index} 段折点 {index}")
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        if north_return and index >= 3 and not north_checked:
            # Correct drift after the hairpin, before the treeline at 5.4.
            # Waiting until 5.6 put the car on the south shoulder.
            await car.relocalize()
            north_checked = True
            progress = path_progress(car.position, leg.points[resume_floor-1:index+1])
            if progress["deviation"] <= NORTH_RETURN_LANE_RADIUS:
                index = resume_floor + progress["segment_index"]
            game.ctx.log(f"北路折返前已核对车位，接回第 {leg.index} 段折点 {index}")
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        if target in (EAST_BANK_BRIDGE_TURN, CAMP_NORTHWEST_APPROACH) and not turn_checked and distance(point, target) <= TURN_CHECK_RADIUS:
            await car.relocalize()
            turn_checked = True
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        if bridge_entry and (not bridge_checked or (
                southeast_line(point, car.heading)[0] > -.004 and unsafe_bridge_entry(point, car.heading))):
            await car.relocalize()
            if unsafe_bridge_entry(car.position, car.heading):
                await recover_southeast()
            game.ctx.log(f"东南横桥已停车核对，车头 {car.heading:.0f}°，桥轴 {SOUTHEAST_BRIDGE_AXIS % 360.:.0f}°，低速对正入桥")
            bridge_checked = True
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        # At the rubble turn the demo selected reverse as soon as the nose pointed
        # west. A stopped car should back into the clear eastern lane from here.
        ready_to_back = (pivot and leg.index == 14 and distance(point, target) < .028
                         and abs(angle_diff_deg(281., car.heading)) < 39.)
        if target == CAMP_NORTHWEST_PIVOT:
            # At the crates the first pass already faced southwest. Chasing
            # the exact pivot at steering lock made two circles in round 23.
            ready_to_back = (point[0] <= target[0] + .006 and distance(point, target) <= .019
                             and abs(angle_diff_deg(222., car.heading)) <= 22.)
        # Brake on entry to the bay. Waiting until y=.360 let the rear wheels
        # climb onto the rubble beside the drums at (.438, .349).
        crossed_reverse_stop = northwest_stop and (
            point[1] <= target[1] - .002 or
            (in_northwest_branch(point) and (point[1] <= target[1] + .018 + car.advance or car.speed < 1. or now - last_progress > 3.8))
        )
        east_stop = target == CAMP_NORTHEAST_BAY
        east_beyond_lane = east_stop and northeast_reverse_needs_runup(point, car.heading)
        handoff_axis_radius = (.010 if leg.index == 1 and index == len(leg.points) - 1 and following
                               else None)
        reached = passed_bend(point, points[index-1], target, exit_point, radius,
                              axis_radius=handoff_axis_radius)
        if east_apron:
            # An approach north of the marker can miss its radius and carry
            # the front wheels onto the bridge before the map check. Brake
            # at the same east-west station as a centered approach.
            mouth = segment_progress(point, target, SOUTHEAST_BRIDGE_ENTRY)
            reached |= point[0] <= target[0] + radius and mouth["deviation"] <= .021
        if exiting and not wait:
            # Allow a parallel offset through the mouth without chasing
            # a marker after it has passed the front axle.
            line = _bridge_line(point, car.heading, departure.stop, departure.mouth)
            marker = _bridge_line(target, car.heading, departure.stop, departure.mouth)
            reached |= line[0] >= marker[0] and abs(line[1]) <= .020
        if not stopping and index == len(leg.points) - 1 and exit_point is not None:
            # A tight turn can put the car on the next road without crossing
            # the end of the incoming segment. Do not circle back to its tip.
            outgoing = segment_progress(point, target, exit_point)
            reached |= outgoing["t_raw"] >= .5 and outgoing["deviation"] <= radius
        if target == CAMP_NORTHEAST_BRIDGE_STOP:
            approach_course, unsafe = northeast_approach(point, car.heading)
            reached = reached or unsafe or at_northeast_stop(point, stalled=now - last_progress > 3.8)
        if southeast_deck and index == 2:
            reached = reached or at_southeast_stop(point, target, advance=car.advance)
        if target == SOUTHEAST_BRIDGE_EXIT:
            along, lateral, _, _ = southeast_line(point, SOUTHEAST_BRIDGE_AXIS)
            reached = reached or (along >= SOUTHEAST_BRIDGE_LENGTH and abs(lateral) <= .020)
        if northeast_deck:
            along, bridge_course, aligned = northeast_bridge_guidance(point, car.heading)
            leaving = target == NORTHEAST_BRIDGE_EXIT
            stalled = now - last_progress > 3.8 and distance(progress_at, point) < .009
            # The last five stopped maps were .024–.047 past the exit.
            # Start braking on the deck, still requiring a measured crossing.
            exit_lead = .020 + car.advance if last_northeast_bridge_fix is None else 0.
            # A collision at 9.5 spun the car across the bridge. Generic steered
            # reverses then drove it under the deck. Check the stopped map first.
            if (not aligned or along < -.003 or stalled or now - active_since > 14.
                    or (leaving and along + exit_lead >= NORTHEAST_BRIDGE_LENGTH)):
                await car.relocalize()
                point = car.position
                along, bridge_course, aligned = northeast_bridge_guidance(point, car.heading)
                no_advance = last_northeast_bridge_fix is not None and along <= last_northeast_bridge_fix + .002
                stuck = (no_advance or (stalled and distance(progress_at, point) < .009)) and along < NORTHEAST_BRIDGE_LENGTH
                if not aligned or along < -.003 or stuck:
                    # An isolated fix outside the lane cannot distinguish a rail
                    # contact from being underneath the bridge. Require continuity.
                    adjustment = bridge_adjustment(point, car.heading, entrance=False)
                    if (adjustment and last_deck_point is not None and distance(point, last_deck_point) <= .025
                            and recoveries < retries and bridge_corrections < 2):
                        recoveries += 1
                        bridge_corrections += 1
                        game.ctx.log(f"东北斜桥受阻，沿桥道短倒后停车复核 {recoveries}/{retries}")
                        await adjust_on_bridge(car, adjustment, entrance=False)
                        await car.relocalize()
                        backed, _, aligned = northeast_bridge_guidance(car.position, car.heading)
                        if aligned and .004 <= along - backed <= .022:
                            last_northeast_bridge_fix = backed
                            last_deck_point = progress_at = car.position
                            active_since = last_progress = time.monotonic()
                            continue
                    await fail_parked_leg(car, leg, index, "东北斜桥停车复核未确认安全通道或倒车净空",
                                          code="overworld_v2_bridge_off_deck")
                last_northeast_bridge_fix = along
                reached = passed_bend(point, points[index-1], target, None, radius)
                progress_at = point
                now = active_since = last_progress = time.monotonic()
            if car.observed_heading is not None and abs(angle_diff_deg(car.observed_heading, car.heading)) <= 10.:
                last_deck_point = point
            else:
                last_deck_point = None
            if leaving:
                reached = along >= NORTHEAST_BRIDGE_LENGTH
        if central_parking:
            reached = distance(point, target) <= radius
        on_east_deck = bridge_entry and beyond_bridge_entrance(point, leg.points[2])
        if bridge_entry:
            reached = ((reached or on_east_deck) and not unsafe_bridge_entry(point, car.heading)
                       and abs(angle_diff_deg(SOUTHEAST_BRIDGE_AXIS, car.heading)) <= SOUTHEAST_ENTRY_YAW)
        if backing:
            lane = BAY_LANES[target]
            along, lateral, _, _ = _bridge_line(point, car.heading, lane.stop, lane.mouth)
            reached |= along <= .007 + car.advance and abs(lateral) <= .018
        if (reached and south_ramp and target == CAMP_SOUTH_ROCK_OUTSIDE and not south_corner_checked
                and point[0] < CAMP_SOUTH_ROCK_EXIT[0] - .008):
            await car.relocalize()
            south_corner_checked = True
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            game.ctx.log(f"南坡前石堆入口停车核对 {car.position[0]:.3f},{car.position[1]:.3f}，车头 {car.heading:.0f}°")
            continue
        if reached and stone_corner and index == 3 and not red_lane_checked:
            # Brake before the narrow gap between the rubble and the verge.
            # Check the marker again from the stopped pose, once per pass.
            await car.relocalize()
            red_lane_checked = True
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            game.ctx.log(f"红墙前停车核对 {car.position[0]:.3f},{car.position[1]:.3f}，车头 {car.heading:.0f}°")
            continue
        if ready_to_back or crossed_reverse_stop or east_beyond_lane or reached:
            if pivot:
                await car.relocalize()
                game.ctx.log(f"营内 {leg.index} 段在路口换倒挡，车头 {car.heading:.0f}°，沿来路起步")
            elif ramp_turn:
                # The outgoing turn goes around the concrete end post. Take the
                # leg-end photo with the wheels stopped; at 19 km/h the moving
                # handoff travelled .024 south while the snapshot was saved.
                if not turn_checked:
                    await car.relocalize()
                    turn_checked = True
                    # Braking may carry us onto the first stretch of the south
                    # road. Do not turn back towards a marker behind the car.
                    outgoing = segment_progress(car.position, target, next_point or CAMP_SOUTH_RAMP[0])
                    if outgoing["t_raw"] < 0. and outgoing["deviation"] > .012:
                        progress_at = car.position
                        active_since = last_progress = time.monotonic()
                        continue
                else:
                    await game.browser.input.release()
                    await _brake_to_rest(game, "Space")
                    car.reset_clock()
            elif (leg.index, index) in ((2, 4), (6, 8), (7, 2), (16, 3)):
                # Reset drift before the lamp, fork, trees and warehouse.
                # At 16.7 the road match jumped left just as the car passed
                # the guide, sending it back north into the opposite wall.
                await car.relocalize()
                point = car.position
            elif northeast_apron:
                await car.relocalize()
                # The stopped map can put us beyond the turn after the leg-end
                # capture. Back along the approach before steering onto the deck.
                turn_x = northeast_turn_start(car.position)
                if car.position[0] > turn_x + .004 and recoveries < retries:
                    await back_to_clearance(car, car.heading, axis=0, stop_at=turn_x)
                    recoveries += 1
            elif target == CAMP_NORTHEAST_BRIDGE_STOP:
                while True:
                    may_correct = recoveries < retries and bridge_corrections < 2
                    if await car.wait_at_stop(leg, index, allow_reverse_correction=may_correct) is not False:
                        point = car.position
                        break
                    adjustment = bridge_adjustment(car.position, car.heading, entrance=True)
                    if not adjustment or not may_correct:
                        await fail_parked_leg(car, leg, index, "东北斜桥入口未确认调整空间",
                                              code="overworld_v2_bridge_off_deck")
                    recoveries += 1
                    bridge_corrections += 1
                    game.ctx.log(f"东北斜桥入口低速调整后重新核对停点 {recoveries}/{retries}")
                    await adjust_on_bridge(car, adjustment, entrance=True)
            elif wait:
                parked_map_before = getattr(game, "last_parked_world_map", None)
                may_correct = recoveries < retries and (east_stop or not reverse_corrected)
                try:
                    parked = await car.wait_at_stop(leg, index, allow_reverse_correction=may_correct)
                except TaskError as error:
                    if not (southeast_deck and index == 2 and error.code == "overworld_v2_bridge_off_deck"
                            and recoveries < retries):
                        raise
                    # The stationary world map from wait_at_stop is authoritative.
                    # Retain the off-deck photo and earn the stop on a fresh crossing.
                    game.ctx.log(f"桥面停车地图实测 {car.position[0]:.3f},{car.position[1]:.3f} 在桥外，按车位调正")
                    car.reset_clock()
                    parked = False
                if parked is False:
                    if southeast_deck:
                        await recover_southeast()
                    else:
                        recoveries += 1
                        reverse_corrected = True
                        if east_stop and northeast_reverse_needs_runup(car.position, car.heading):
                            game.ctx.log(f"东北倒车偏离停点，沿土路前进对正再倒 {recoveries}/{retries}")
                            await return_to_northeast_runup(car)
                    progress_at = car.position
                    active_since = last_progress = time.monotonic()
                    continue
                parked_map_after = getattr(game, "last_parked_world_map", None)
                if leg.index == 3 and index == 8 and at_west_tower(car.position, car.heading):
                    recoveries = await back_from_west_tower(car, leg, index, recoveries, retries)
                    point = car.position
                if leg.index == 12 and index == 8:
                    recoveries = await south_turn_runup(car, leg, recoveries, retries)
                    point = car.position
                before_at = parked_map_before[0] if parked_map_before else -math.inf
                if parked_map_after and parked_map_after[0] > before_at:
                    # The next segment may use the bounded parked-map
                    # rejoin, never a live movement estimate.
                    parked_map_handoff = index
            elif central_parking:
                await car.relocalize()
                parking_checks += 1
                error = distance(car.position, target)
                game.ctx.log(f"中央停车大地图偏差 {error:.3f}")
                if error > CENTRAL_PARKING_RADIUS:
                    if parking_checks > min(2, retries):
                        await fail_parked_leg(car, leg, index, "中央停车区外重新靠近次数已用尽")
                    game.ctx.log(f"中央停车位尚差 {error:.3f}，按零速大地图车位重新靠近")
                    progress_at = car.position
                    active_since = last_progress = time.monotonic()
                    continue
            elif east_apron:
                # The leg-end photo and journal write can take a second. Brake
                # before the handoff so a diagonal approach cannot coast off the lip.
                await game.browser.input.release()
                await _brake_to_rest(game, "Space")
            if target in CAMP_BRIDGE_MARKERS:
                events.append({"name": CAMP_BRIDGE_MARKERS[target], "point": point,
                               "heading": car.heading, "time": time.time()})
            if stopping or target in CAMP_BRIDGE_MARKERS:
                resume_floor = index + 1
            index += 1
            active_since = last_progress = time.monotonic()
            progress_at = point
            continue
        # A minimap correction can move the estimate even with the wheels pinned.
        if car.speed > 0. and distance(progress_at, point) >= .009:
            progress_at, last_progress = point, now
        deviation = segment_progress(point, points[index-1], target)["deviation"]
        parked_map_recheck = parked_map_handoff == index - 1 and deviation > .075
        blocked = now - last_progress > 3.8 or parked_map_recheck
        if southeast_deck and index == 2:
            along, lateral, yaw, _ = southeast_line(point, car.heading)
            if along > .005 and (abs(yaw) > 20. or lateral < -.010 or lateral > .009):
                await car.relocalize()
                point = car.position
                along = southeast_line(point, car.heading)[0]
                if not at_southeast_stop(point, target) and (
                        along >= SOUTHEAST_EXIT_RECOVERY or unsafe_bridge_entry(point, car.heading)):
                    await recover_southeast()
                progress_at = car.position
                active_since = last_progress = time.monotonic()
                continue
        if southeast_deck and index == 3:
            # A sudden yaw at zero speed beside the rail must be checked
            # before another W+turn command, not after the road stall timer.
            _, lateral, yaw, _ = southeast_line(point, car.heading)
            if blocked or abs(yaw) > 21. or abs(lateral) > .011 or now - active_since > 14.:
                await car.relocalize()
                _, lateral, yaw, _ = southeast_line(car.position, car.heading)
                if not passed_bend(car.position, points[index-1], target, None, radius) and (
                        abs(yaw) > 21. or abs(lateral) > .011 or blocked and distance(progress_at, car.position) < .009):
                    recoveries = await realign_southeast_exit(car, leg, index, recoveries, retries)
                progress_at = car.position
                active_since = last_progress = time.monotonic()
                continue
        check_apron = (south_climb and not ramp_runup_used and recoveries < retries
                       and south_ramp_runup_pose(point, car.heading))
        east_guide = leg.index == 10 and target in (EAST_BANK_BRIDGE_TURN, EAST_BANK_GUIDE)
        check_mouth = east_guide and on_east_bridge_mouth(point, car.heading)
        # c2e7eb3d: 6→47 km/h and 212→342°. Recheck before another W+turn.
        east_fork = leg.index == 10 and index in (5, 6)
        turned_back = (east_fork and not east_lane_checked and point[1] < .660
                       and abs(angle_diff_deg(car.heading, bearing_deg(points[index-1], target))) > 75.)
        if not northeast_deck and (check_apron or check_mouth or turned_back or blocked
                                   or deviation > .075 or now - active_since > 14.):
            await car.relocalize()
            point = car.position
            if east_guide and on_east_bridge_mouth(point, car.heading):
                # The stopped map supersedes the missed through points. Leg 11
                # still checks the entrance, heading and mandatory mid-deck stop.
                game.ctx.log("停车地图确认车头已沿东南桥入口朝西，结束东岸引导并交给入桥检查")
                break
            if east_fork and point[1] < .660 and (turned_back or at_east_bank_rocks(point, car.heading)
                    or segment_progress(point, points[index-1], target)["deviation"] > .075):
                east_lane_checked = True
                if at_east_bank_rocks(point, car.heading):
                    if recoveries >= retries:
                        await fail_parked_leg(car, leg, index, "东岸石堆调整次数已用尽")
                    recoveries += 1
                    game.ctx.log(f"东岸内岔石堆前，低速倒回南侧横路并复核 {recoveries}/{retries}")
                    if not await back_around_east_bank_rocks(car):
                        await fail_parked_leg(car, leg, index, "东岸石堆停车地图未确认倒出净空")
                    point = car.position
                lane = path_progress(point, points[3:7])
                rejoin = max(resume_floor, 4 + lane["segment_index"])
                south = bearing_deg(points[rejoin-1], points[rejoin])
                if lane["deviation"] > .023 or abs(angle_diff_deg(car.heading, south)) > 80.:
                    await fail_parked_leg(car, leg, index, "东岸转向后停车地图未确认仍在南行道路上")
                index = rejoin
                game.ctx.log(f"东岸停车地图已核对南行道路与朝向，接回 10.{index}")
                progress_at = point
                active_since = last_progress = time.monotonic()
                continue
            at_waypoint = passed_bend(point, points[index-1], target, exit_point, radius,
                                      axis_radius=handoff_axis_radius)
            if central_parking:
                if distance(point, target) <= CENTRAL_PARKING_RADIUS:
                    parking_checks += 1
                    break
                at_waypoint = False
            if bridge_entry:
                at_waypoint = ((at_waypoint or beyond_bridge_entrance(point, leg.points[2])) and
                               not unsafe_bridge_entry(point, car.heading) and
                               abs(angle_diff_deg(SOUTHEAST_BRIDGE_AXIS, car.heading)) <= SOUTHEAST_ENTRY_YAW)
            if southeast_deck and index == 2 and at_southeast_stop(point, target):
                continue
            if target == CAMP_NORTHEAST_BRIDGE_STOP:
                # Never use the generic steered reverse beside the entrance drums.
                if at_waypoint or at_northeast_stop(point, stalled=blocked):
                    continue
                along, _, _ = northeast_bridge_guidance(point, car.heading)
                if along >= -.012:
                    await fail_parked_leg(car, leg, index, "东北斜桥入口受阻，无法确认桥道",
                                          code="overworld_v2_bridge_off_deck")
            if south_climb and not ramp_runup_used and recoveries < retries and (
                    check_apron or south_ramp_runup_pose(point, car.heading)):
                ramp_runup_used = True
                if south_ramp_runup_pose(point, car.heading):
                    # The wide entry needs room to reach the centreline
                    # before the front wheels meet the rubble at y=.624.
                    wide = point[0] > CAMP_SOUTH_RAMP_STRAIGHT[0][0] + .028
                    stop_at = .663 if wide else point[1] + .015
                    while car.position[1] < stop_at - .005:
                        if recoveries >= retries:
                            await fail_parked_leg(car, leg, index, "南坡前未退够对正距离")
                        recoveries += 1
                        await back_to_clearance(car, car.heading, axis=1, stop_at=stop_at, seconds=4.)
                    index = leg.points.index(CAMP_SOUTH_RAMP_STRAIGHT[0])
                progress_at = car.position
                active_since = last_progress = time.monotonic()
                continue
            if handoff_axis_radius is not None and not at_waypoint and not handoff_fix_used:
                handoff_fix_used = True
                if await rejoin_route_axis_after_map_fix(car, leg, handoff_axis_radius):
                    progress_at = car.position
                    active_since = last_progress = time.monotonic()
                    continue
            if at_waypoint:
                continue
            if southeast_deck and index <= 2 and (blocked or unsafe_bridge_entry(point, car.heading)):
                await recover_southeast()
                progress_at = car.position
                active_since = last_progress = time.monotonic()
                continue
            outside = segment_progress(point, points[index-1], target)["deviation"] > .075
            if backing and not blocked and not outside:
                progress_at = point
                active_since = last_progress = time.monotonic()
                continue
            if (outside and leg.terrain == "road" and not backing and blocked
                    and parked_map_handoff == index - 1 and not (north_return and blocked)):
                # A stopped map can move behind the most recent handoff. Only
                # rejoin a short, measured road window after that parked-map
                # recheck, never an arbitrary map point or a stale frame.
                earlier = recent_route_rejoin_index(point, leg.points, index, resume_floor)
                if earlier is not None:
                    index, target, outside, blocked = earlier, points[earlier], False, False
                    parked_map_handoff = None
                    game.ctx.log(f"营内停车地图回到近端路段，接回第 {leg.index} 段折点 {index}")
            ramp_runup = (blocked and retries > 0 and not ramp_runup_used and target == CAMP_RAMP_CREST
                          and .448 <= point[0] <= .470 and .560 <= point[1] <= .590)
            ramp_barrel = (ramp and blocked and index in (4, 5, 6) and .446 <= point[0] <= .465
                           and .589 <= point[1] <= .607 and 32. <= car.heading <= 105.)
            west_rocks = ramp and blocked and .405 <= point[0] <= .448 and .546 <= point[1] <= .598
            red_wall_verge = (leg.index == 14 and index in (4, 5) and blocked and
                              .617 <= point[0] <= .637 and .448 <= point[1] <= .482 and
                              abs(angle_diff_deg(0., car.heading)) <= 35.)
            south_entry_rock = (south_entry and blocked and .435 <= point[0] <= .451
                                and .763 <= point[1] <= .792 and 285. <= car.heading <= 345.)
            if south_entry_rock and not cleared_south_entry_rock and recoveries < retries and not outside:
                progress_before_rock = point
                cleared_south_entry_rock = True
                recoveries += 1
                game.ctx.log("中央南口内侧石头受阻，向东南倒回土路再转北")
                await back_to_clearance(car, 311., axis=0, stop_at=.463)
                if car.position[0] < .454 and recoveries < retries:
                    # At (.448,.777), 344°, steering in reverse left the parked
                    # pose unchanged. Unwind the wheels and back along the lane.
                    recoveries += 1
                    game.ctx.log("中央南口未退到东侧土路，沿当前车身直倒，再用停车地图核对")
                    await back_to_clearance(car, car.heading, axis=1, stop_at=.800, seconds=5.)
                point = car.position
                game.ctx.log(f"中央南口倒车后实测 {point[0]:.3f},{point[1]:.3f}，车头 {car.heading:.0f}°")
                if point[0] >= .454 or (point[1] >= .795 and point[1] - progress_before_rock[1] >= .010):
                    index = 9
                    game.ctx.log("停车地图已确认退出乱石，接回 12.9，沿右侧路线向北")
                    progress_at = point
                    active_since = last_progress = time.monotonic()
                    continue
            if red_wall_verge and not backed_off_red_wall and recoveries < retries and not outside:
                # In round 24 a short reverse freed only .002 before the car
                # drove onto the same verge. Back southwest into the dirt lane.
                game.ctx.log("红砖房右侧路肩受阻，向左后方倒回土路，停车核对退距")
                backed_off_red_wall = True
                recoveries += 1
                await back_to_clearance(car, 14., axis=1, stop_at=.497)
                point = car.position
                if point[1] >= .484:
                    index = 4
                    progress_at = point
                    active_since = last_progress = time.monotonic()
                    continue
            if north_return and blocked and not backing and recoveries < retries:
                road = leg.points[resume_floor-1:index+1]
                if path_progress(point, road)["deviation"] <= .080:
                    rejoin, recoveries = await back_onto_north_road(car, points, resume_floor, index, recoveries, retries)
                    point = car.position
                    if rejoin is not None:
                        index = rejoin
                        game.ctx.log(f"北路脱困后按停车地图接回第 {leg.index} 段折点 {index}")
                        progress_at = point
                        active_since = last_progress = time.monotonic()
                        continue
            if (outside or red_wall_verge or south_entry_rock or (west_rocks and recoveries >= 1) or (ramp_barrel and cleared_ramp_barrel)
                    or recoveries >= retries):
                reason = "连续行驶后仍未接回当前路段"
                if red_wall_verge:
                    reason = "第 14 段红砖房右侧路肩受阻，停车复核未能接回土路"
                elif south_entry_rock:
                    reason = "中央南入口乱石处倒车后仍未确认退回土路"
                elif north_return:
                    reason = "第 5 段北路折返受阻，停车复核未能接回土路"
                elif northwest_stop:
                    reason = "西北支路倒车受阻，停车地图复核仍未到示范停点"
                elif east_stop and blocked:
                    reason = f"东北角倒车仍受阻，停车地图距示范停点 {distance(point, target):.3f}"
                await fail_parked_leg(car, leg, index, reason)
            if leg.index == 3 and index == 9 and blocked and at_west_tower(point, car.heading):
                recoveries = await back_from_west_tower(car, leg, index, recoveries, retries)
                progress_at = car.position
                active_since = last_progress = time.monotonic()
                continue
            recoveries += 1
            if (west_fence and index in (1, 2) and .422 <= point[0] <= .438
                    and .374 <= point[1] <= .390 and 175. <= car.heading <= 222.):
                # A return to the sign at (.432,.382) is upstream of the east
                # bypass, even if rolling odometry already credited 16.1.
                game.ctx.log(f"西排路牌前受阻，退回北侧支路再从东侧绕行 {recoveries}/{retries}")
                await back_to_clearance(car, 205., axis=1, stop_at=.362, seconds=2.6)
                x, y = car.position
                if not (.420 <= x <= .457 and .342 <= y <= .391 and 145. <= car.heading <= 240.):
                    await fail_parked_leg(car, leg, index, "西排倒车后未确认仍在北侧支路")
                if point[1] - y < .009 or y > .370:
                    await fail_parked_leg(car, leg, index, "西排路牌前未退够转向距离")
                index = 1
            elif blocked and west_fence and .430 <= point[0] <= .452 and .431 <= point[1] <= .455:
                await back_to_clearance(car, 193., axis=1)
                index = 2
            elif blocked and west_fence and .412 <= point[0] <= .433 and .515 <= point[1] <= .553:
                # At (.419,.529), 176°, five steered reverses towards 153°
                # gave the same parked map. Free the wheels straight first,
                # then require measured clearance before resuming the lane.
                recoveries, _ = await reverse_past_obstacle(
                    car, target, recoveries, retries, 1, minimum_clearance=.035)
                index = 7 if car.position[1] < .495 else 8
            elif (blocked and southwest_barracks and not backed_off_southwest_barracks and
                  .147 <= point[0] <= .164 and .821 <= point[1] <= .839 and 290. <= car.heading <= 345.):
                # The nose at (.155,.831) is on the grass inside the corner. A short
                # straight reverse moved only .002 before driving onto the same shoulder.
                backed_off_southwest_barracks = True
                game.ctx.log("西南营房内侧草肩受阻，直倒回南侧土路，再绕西侧弯")
                await back_to_clearance(car, car.heading, axis=1, stop_at=.854)
                if car.position[1] >= .846:
                    index = 5
            elif blocked and backing:
                lane = BAY_LANES[target]
                start = car.position
                while True:
                    aim = car.heading
                    along, lateral, _, _ = _bridge_line(car.position, aim, lane.stop, lane.mouth)
                    # On the right shoulder a straight pull put the rear wheel
                    # back on the rock. Swing north, alternating with a straight
                    # pull if pinned. Leave the opposite wall and first reverse alone.
                    if east_stop and lateral > 0. and along > 2 * REVERSE_STOP_RADIUS:
                        if recoveries % 2:
                            aim += min(29., max(0., angle_diff_deg(0., aim)))
                    elif recoveries == 2:
                        turn = angle_diff_deg(bearing_deg(car.position, lane.mouth), aim)
                        aim += max(-30., min(30., turn))
                    await pull_forward_from_reverse(car, aim, travel=.022, seconds=5.)
                    moved = distance(start, car.position)
                    outcome = "已腾位，重新倒车" if moved >= .010 else "腾位不足"
                    game.ctx.log(f"倒车受阻，前移目标 {aim:.0f}°，实测 {moved:.3f}，{outcome} {recoveries}/{retries}")
                    if moved >= .010:
                        break
                    if recoveries >= retries:
                        await fail_parked_leg(car, leg, index, "倒车受阻，未能前移腾位")
                    recoveries += 1
            elif (blocked and northwest_turn and not backing and not backed_off_northwest_sign and
                  .414 <= point[0] <= .438 and .373 <= point[1] <= .391 and 260. <= car.heading <= 326.):
                # At (.426,.382), steering at full lock moved less than .003 across three
                # reverses. Back straight until the front clears the sign, then re-enter on dirt.
                backed_off_northwest_sign = True
                game.ctx.log("西北路牌旁受阻，直倒回土路，停车核对退距")
                await back_to_clearance(car, car.heading, axis=0, stop_at=.451)
                if car.position[0] >= point[0] + .012:
                    index = leg.points.index(CAMP_NORTHWEST_APPROACH)
            elif (leg.index == 13 and index <= 2 and blocked and
                  .466 <= point[0] <= .485 and .729 <= point[1] <= .761 and 20. <= car.heading <= 75.):
                # At (.473,.743) three short steered reverses left the same
                # wheel against the fence. Back straight to the painted lane.
                game.ctx.log("中央南入口右侧围栏受阻，沿车身直退回黄线路面")
                await back_to_clearance(car, car.heading, axis=0, stop_at=.456)
                if car.position[0] <= .463:
                    index = 1 if car.position[1] > leg.points[1][1] else 2
            elif ramp_barrel:
                # The right barrel is outside the concrete. A 0.9 s tap moved
                # the parked map by only .002 before the front wheel touched it again.
                cleared_ramp_barrel = True
                game.ctx.log("缓坡右侧油桶受阻，倒回坡前草地，重新对准坡心")
                await back_to_clearance(car, 84., axis=0, stop_at=.417)
                if car.position[0] <= .427:
                    index = 3
            elif blocked and ramp and index <= 3 and .405 <= point[0] <= .431 and .544 <= point[1] <= .568:
                await back_to_clearance(car, 135., axis=1)
                index = 1
            elif blocked and ramp and index <= 4 and .409 <= point[0] <= .435 and .568 < point[1] <= .592:
                # Front-left wheel against the loose rocks before the ramp.
                # Reverse southwest into the grass before aiming past their tip.
                await back_to_clearance(car, 59., axis=0)
                index = 2
            elif ramp_runup:
                # A short reverse left the front wheels hanging over the lip.
                # Back straight down the ramp, then climb with a rolling start.
                ramp_runup_used = True
                await back_to_clearance(car, 79., axis=0)
                index = 4
            elif (blocked and leg.index == 4 and index == 10 and not bypassed_north_rock
                  and .327 <= point[0] <= .349 and .154 <= point[1] <= .174
                  and abs(angle_diff_deg(20., car.heading)) <= 22.):
                # The recorded north-facing car was south of the eastbound road.
                # Approaching the waypoint immediately after reversing hit the same rock.
                bypassed_north_rock = True
                game.ctx.log("北侧外环石头前受阻，退够车距后向右低速绕回土路")
                await back_to_clearance(car, car.heading, axis=1, stop_at=point[1]+.033, seconds=4.)
                if car.position[1] - point[1] >= .018:
                    aim = bearing_deg(car.position, (target[0]+.018, point[1]))
                    game.ctx.log(f"倒车净空已确认，前进绕石，车头 {car.heading:.0f}°，目标 {aim:.0f}°")
                    await pull_forward_from_reverse(car, aim, travel=.045, seconds=5.)
            elif blocked and not backing:
                at_south_rock = south_ramp and .442 <= point[0] <= .471 and .635 <= point[1] <= .650
                same_spot = last_generic_block is not None and distance(point, last_generic_block) <= .018
                same_spot_strikes = same_spot_strikes + 1 if same_spot else 1
                last_generic_block = point
                # Count collisions, not reverse attempts. On the south ramp
                # three attempts freed the wheels once. Counting them as three
                # impacts demanded .032 on the next hit, past the rear wall.
                recoveries, _ = await reverse_past_obstacle(
                    car, target, recoveries, retries, same_spot_strikes, south_rock=at_south_rock)
                rejoin_index = getattr(car, "_camp_route_rejoin_index", None)
                if rejoin_index is not None:
                    index = rejoin_index
                    recoveries += getattr(car, "_camp_route_rejoin_attempts", 1)
                    car._camp_route_rejoin_index = None
                    car.game.ctx.log(f"中央东北角脱困后接回第 {leg.index} 段折点 {index}")
                elif (leg.index == 10 and index == 5 and resume_floor <= 3 and not east_reverse_rejoined
                      and east_bank_reverse_rejoin(car.position, car.heading, leg.points)):
                    # back_to_clearance just released the keys and read the stopped map.
                    east_reverse_rejoined = True
                    index = 3
                    game.ctx.log("东岸倒车后停车地图确认仍在南行道路上，接回 10.3")
                if at_south_rock and car.position[0] < .451:
                    outside_point = CAMP_SOUTH_ROCK_OUTSIDE if car.position[0] < .444 else CAMP_SOUTH_ROCK_EXIT
                    if outside_point in leg.points:
                        index = leg.points.index(outside_point)
            progress_at = car.position
            active_since = last_progress = time.monotonic()
            continue
        lead = (.028 if narrow else .042) + min(.016, car.speed * .0004)
        if northwest_turn:
            lead = .013
        elif south_entry and index >= 10:
            lead = .033
        elif south_entry:
            lead = .016
        elif (stone_corner and index >= 4) or red_wall_turn or pivot:
            lead = .017
        elif ramp and index in (3, 4):
            lead = .024
        elif target == CAMP_SOUTH_ROCK_OUTSIDE and point[1] < .635:
            # A long lookahead cut through the barrels at (.446,.647).
            lead = .021
        elif target == CAMP_SOUTH_ROCK_EXIT:
            lead = .013
        elif ramp or south_climb:
            lead = .019
        elif southeast_deck:
            lead = .016
        elif east_turn or northeast_entry:
            lead = .029
        elif southwest_rock or southwest_barracks:
            lead = .014
        elif leg.index == 6 and index >= len(leg.points)-2 and following:
            # Start the left turn before the drum at 6.12. Waiting until
            # the leg-end photo sent the car into the crates at (.214,.587).
            lead = .065
        elif north_bend:
            lead = .021
        elif southwest_exit or southwest_fork or west_fence or ridge_bend:
            lead = .025
        ahead = points
        if stopping or target in (CAMP_SOUTH_ROCK_EXIT, CAMP_NORTHWEST_EXIT):
            ahead = points[:index+1]
        elif leg.end in CAMP_REVERSE_BAYS:
            ahead = leg.points[:-1]
        horizon = lead + car.advance
        aim = bearing_deg(point, driving_target(point, ahead, index, horizon))
        if leg.index == 2 and index in (7, 8):
            # The lamp is on the west shoulder at (.132,.788). Clear it
            # before crossing the fork, then turn left ahead of the crates
            # so the checkpoint photo is taken with the wheels already west.
            if point[1] - car.advance > .792:
                aim = bearing_deg(point, (.137, point[1] - .024))
            elif point[1] > .754 and point[0] > .116:
                aim = bearing_deg(point, (.105, .764))
        if west_fence and 6 <= index <= 9 and .442 <= point[1] <= .530:
            # Chasing 16.7 from x=.372 aimed at 137° and swung across
            # the dirt track into the fence rubble. Ease back along the
            # west half of the lane instead of cutting diagonally across.
            lane = bearing_deg(point, (.390, point[1] + .033)) % 360.
            aim = max(163., min(202., lane))
        if leg.index == 3 and 6 <= index <= 9 and point[0] < .065 and .580 <= point[1] <= .685:
            # Aiming all the way to 3.9 re-hit the tower even after .027
            # of confirmed reverse. Pass its eastern side before heading north.
            aim = min(48., bearing_deg(point, (.070, min(.580, point[1] - .014))))
        clear_north_drums = (leg.index == 4 and index in (6, 7) and not recoveries
                             and .098 <= point[0] <= .13 and .166 < point[1] - car.advance <= .205
                             and (point[0] >= .104 or point[1] <= .184)
                             and abs(angle_diff_deg(car.heading, 0.)) <= 35.)
        if clear_north_drums:
            # Once past the left crates, even a start at (.101,.181)
            # struck the right drums at (.122,.171) with full right lock.
            aim = max(-16., bearing_deg(point, (.109, point[1] - .020)))
        if ridge_bend and index <= 3 and point[0] > .203 and .203 <= point[1] <= .224:
            # Starting at (.219,.212) with left lock strands the car on
            # the inner rock at (.209,.227). Stay westbound on the southern
            # shoulder, opening the left turn as the rock falls behind.
            # A moving car needs more lead than a stopped one. At 21 km/h
            # waiting until x=.205 to turn took the car onto the far bank.
            projected_x = point[0] - car.advance - min(.006, .28 * car.speed * CAMP_UNITS_PER_KMH_SECOND)
            west = 270. + max(0., min(7., 1000. * (point[1] - .210)))
            aim = min(west, max(218., 236. + (projected_x - .203) * 2400.))
        if leg.index == 6 and 8 <= index <= 11 and .378 <= point[1] < .486 - car.advance:
            # Two westward road matches at the crates steered the car
            # east over the lip at 6.10. Stay on the dirt to the foot of
            # the slope before looking ahead to the turn towards 6.11.
            lane = bearing_deg(point, (leg.points[10][0], max(.470, point[1] + .030)))
            aim = 180. + max(-16., min(16., angle_diff_deg(lane, 180.)))
        if stone_corner and index == 5:
            # The outer guide clears the rubble. If the nose already runs wide
            # of the approach, blend towards the next guide before the grass
            # catches the front wheels. Never cut inside the turn.
            _, lateral, yaw, _ = _bridge_line(point, car.heading, points[index-1], next_point)
            drift = lateral + horizon * math.sin(math.radians(yaw))
            correction = math.degrees(math.atan2(max(0., drift), horizon))
            aim -= min(correction, max(0., angle_diff_deg(aim, bearing_deg(point, next_point))))
        if stone_corner and index in (5, 6) and point[0] >= .612:
            # Once the nose clears the rubble, begin the left arc before
            # the right wheels climb the verge. Do not steer back towards
            # the outer guide when a previous correction has taken effect.
            lead_in = .460 - point[1] + car.advance
            if lead_in >= 0.:
                aim = min(aim, -min(52., 6. + 2200. * lead_in))
        if stone_corner and index == 6 and point[0] < .612 and point[1] < .448:
            # The last guide is almost underneath the car. Countersteering
            # to face it left the nose at 333° and reversed into the post.
            # Finish the arc towards the dirt before braking to change gear.
            aim = min(aim, -40.)
        # The approach is westbound. At 12.8 a car still facing 265° has
        # enough steering lock but too little road to carry speed to the west.
        # Aim at the north edge of the stop, then follow the painted lane.
        entering_south_turn = (
            leg.index == 12 and 235. <= car.heading <= 335. and (
                (index in (7, 8) and distance(point, leg.points[8]) < .030)
                or index in (9, 10)
            )
        )
        if entering_south_turn:
            if index <= 8:
                x, y = leg.points[8]
                aim = bearing_deg(point, (x + .002, y - .005))
            else:
                aim = bearing_deg(point, (.460, min(.777, point[1] - .012)))
        correcting_south_lane = (south_entry and index in (9, 10, 11)
                                 and point[0] < .454 and point[1] > .765)
        if correcting_south_lane:
            # A long lookahead from the west verge aims almost parallel to the
            # rocks. Rejoin the dirt to the right before accelerating north.
            aim = bearing_deg(point, (.459, point[1] - .012))
        if (target == CAMP_SOUTH_ROCK_EXIT and
                (point[1] + car.advance >= .650 or point[0] >= target[0] - .008)
                or south_bend and target in CAMP_SOUTH_RAMP_BEND[:2]):
            # The left rubble at (.480,.642) and the right brick corner
            # at (.492,.661) leave a narrow opening. Take it nearly due
            # east, then blend onto the ramp approach past the rubble.
            if point[1] <= .657:
                blend = min(1., max(0., (point[0] - .463) / .032))
                lane_y = .649 + blend * (SOUTH_RAMP_DIRT_Y - .649)
                aim = max(67., min(97., bearing_deg(point, (point[0]+.021, lane_y))))
                if point[0] < .462 and 95. < car.heading < 145.:
                    aim = min(83., aim)
            else:
                aim = max(45., bearing_deg(point, (point[0]+.013, SOUTH_RAMP_DIRT_Y)))
        elif south_bend and point[0] + car.advance >= SOUTH_RAMP_TURN_X:
            # Turn progressively from east to north. Aiming at the next
            # dot alone sent the steering back to the right at x=.517.
            # On a deeper line at y=.652 the same arc met the west
            # rubble. Keep the early turn on the tight line at y=.637.
            extra = min(.003, max(0., point[1] - SOUTH_RAMP_DIRT_Y))
            width = CAMP_SOUTH_RAMP_STRAIGHT[0][0] - SOUTH_RAMP_TURN_X
            through = max(0., point[0] + car.advance - SOUTH_RAMP_TURN_X - extra)
            aim = 90. * max(0., 1. - through / width)
        elif south_bend:
            # Stay parallel on the flat dirt (y=.641–.645). Steering back
            # south for a few pixels of error hit the pole on the right.
            lateral = point[1] - SOUTH_RAMP_DIRT_Y
            correction = lateral - max(-.003, min(.003, lateral))
            aim = max(72., min(98., 90. - math.degrees(math.atan2(correction, .022))))
        if south_climb and abs(point[0] - CAMP_SOUTH_RAMP_CREST[0]) <= .038:
            # Keep the nose on the lane centre as the front wheels crest. Aiming
            # at the nearly coincident waypoint swung the car across the incline.
            lane_x = south_ramp_lane_x(point[1])
            after_rubble = (last_generic_block and .529 <= last_generic_block[0] <= .545
                            and .623 <= last_generic_block[1] <= .638)
            if point[1] > CAMP_SOUTH_RAMP_STRAIGHT[0][1]:
                # The axle stopped at y=.637 before the old .635 trigger.
                # Aim into the gap on the dirt. Unwind early if the front
                # wheels already project east of the slab's centre line.
                front = point[0] + (.012 + car.advance) * math.sin(math.radians(car.heading))
                lane_x = max(CAMP_SOUTH_RAMP_CREST[0], lane_x - max(0., front - lane_x))
            lane = bearing_deg(point, (lane_x, point[1] - .027))
            limit = 30. if point[1] > CAMP_SOUTH_RAMP_STRAIGHT[0][1] or point[0] > .551 else 14.
            if ramp_runup_used and point[0] > .558 and point[1] >= .640:
                limit = 44.
            aim = max(-limit, min(limit, angle_diff_deg(lane, 0.)))
            if after_rubble and .512 <= point[0] < .536 and .630 <= point[1] <= .660:
                # A long retreat put the car back on dirt at (.522,.647),
                # facing 59°. Clamping immediately to 30° hit the same rock
                # at x=.530. Restore the eastward arc before aiming north.
                remaining = .536 - point[0] - car.advance
                aim = max(aim, min(60., 17. + 3000. * remaining))
        if leg.index == 10 and 2 <= index <= 4 and point[1] < .550:
            # The original chord through (.911,.508) clips the raised
            # platform and drums. Stay on the dirt east of them, then
            # blend onto the original southbound line before the fork.
            lane_x = points[4][0] + .007 * min(1., (.550 - point[1]) / .025)
            aim = 180. - max(-18., min(18., math.degrees(math.atan2(lane_x - point[0], .027))))
        if east_apron or (east_turn and turn_checked and point[1] >= target[1]):
            # A late turn already level with the apron must align with the
            # deck. Aiming at the nearby guide can swing the nose past north.
            aim = southeast_bridge_course(point)
        if southeast_deck:
            # Past the drums, follow the bridge axis. Chasing the offset
            # marker at the west end steered the left wheels onto the rail.
            aim = southeast_bridge_course(point) if index <= 2 else southeast_exit_course(point)
        if target == CAMP_NORTHEAST_BRIDGE_STOP:
            aim = approach_course
        if northeast_deck:
            aim = bridge_course
        if exiting:
            course, remaining, _, _, _ = departure.departure(point, car.heading)
            # Blend onto the next bend only after passing the narrow opening.
            blend = min(1., max(0., -remaining / .025))
            aim = course + blend * angle_diff_deg(aim, course)
        if backing:
            lane = BAY_LANES[target]
            aim = lane.reverse(point, car.heading, car.speed)
        if ramp and index >= 5 and .568 <= point[1] <= .584:
            aim = max(70., min(93., aim))
        turn = abs(angle_diff_deg(aim, car.heading))
        desired = 27. if narrow else 37.
        if east_apron:
            desired = 10.
        elif leg.index == 3 and 3 <= index <= 9:
            desired = 18. if index <= 6 else (10. if now < car.slow_until else 13.)
        elif east_turn:
            desired = 10. if now < car.slow_until else 13.
        elif leg.index == 10 and index >= 2:
            # Slow before the rock island, while still on the straight.
            desired = 13. if now < car.slow_until else 18.
        elif leg.index == 11:
            turning_in = bridge_entry and abs(angle_diff_deg(SOUTHEAST_BRIDGE_AXIS, car.heading)) > SOUTHEAST_ENTRY_YAW
            desired = 8. if turning_in or now < car.slow_until else 10.
        elif leg.index == 12 and index <= 5:
            desired = 20. if index == 1 or index >= 4 else 25.
        elif northeast_deck:
            desired = 7. if turn > 18. else 12.
        elif target == CAMP_NORTHEAST_BRIDGE_STOP:
            desired = 8. if turn > 18. or now < car.slow_until else 10.
        elif northeast_entry:
            desired = 11. if northeast_apron or index >= 5 else 16.
        elif leg.index == 4 and index >= 13:
            # The downhill starts before the final two markers. Entering
            # at 37 let the car reach 57 before the first brake took effect.
            desired = 20. if index == 13 else 16.
        elif north_return and index <= 2:
            desired = 16.
        elif red_wall_turn:
            desired = 19. if index <= 4 else 15.
        elif target == CAMP_NORTHWEST_EXIT:
            desired = 15.
        elif leg.index == 6 and 8 <= index <= 10:
            desired = 13.
        elif ridge_bend:
            # Keep the cap past the fallen trunks. Accelerating at 6.8
            # while still on the bank previously rolled the car.
            desired = 14. if index < 4 else 16.
        elif (leg.index == 6 and index >= 11) or (leg.index == 7 and index <= 2):
            desired = 15.
        elif leg.index == 7 and index <= 8:
            desired = 19. if index == 3 else 23.
        elif leg.index == 8:
            desired = 23.
        elif west_fence:
            desired = 14. if 4 <= index <= 9 else 21.
        elif south_entry:
            # The westbound dirt road folds north in less than one normal
            # waypoint radius. Entering at 38 km/h carried the left wheels onto the rock.
            desired = 16. if index == 6 else 13.
            if entering_south_turn or correcting_south_lane:
                desired = 9.
        elif ramp:
            desired = 28. if index >= 5 else 19.
            if index in (3, 4):
                desired = 16.
        elif rock_turn or (south_ramp and next_point == CAMP_SOUTH_ROCK_OUTSIDE):
            desired = 15. if point[1] >= .650 or point[0] >= .450 else 20.
        elif south_bend:
            desired = 12. if point[0] >= .495 or turn > 30. else 15.
        elif south_climb:
            desired = 12. if point[1] > .625 and (turn > 15. or point[0] > .553) else 28.
        elif southwest_rock:
            # The three passes cleared this rock at 13–18 km/h. At 37 the
            # car ricocheted into the wall before it could finish the bend.
            desired = 24. if index == 1 else 18.
        elif southwest_exit:
            desired = 12. if leg.index == 2 else 15.
        elif southwest_barracks:
            desired = 22. if index == 4 else 17.
        elif southwest_fork:
            desired = 23.
        elif north_bend:
            desired = 16. if index <= 5 or (index == 10 and point[0] < .286) else 22.
        if not backing and leg.end in BAY_LANES and distance(point, leg.points[-2]) < .060:
            # The approach to the bays is shorter than a normal road bend.
            # Settle before turning across the verge beside the crates.
            desired = min(desired, BAY_LANES[leg.end].speed)
        if stone_corner:
            desired = min(desired, 15. if index >= 4 else 17.)
        if exiting:
            desired = min(desired, departure.speed)
            if leg.index == 15:
                # From a measured 278° bay exit, 24 km/h and a late left
                # correction sent the car south onto the fence-side rocks.
                desired = min(desired, 10. if now < car.slow_until else 13.)
        if northwest_turn:
            desired = min(desired, 15.)
        if backing:
            desired = 13. if turn > 15. or distance(point, lane.stop) < .030 else 15.
        if turn > 60.:
            desired = min(desired, 16.)
        elif turn > 28.:
            desired = min(desired, 23.)
        if clear_north_drums:
            desired = min(desired, 15.)
        if leg.index == 4 and index in (9, 10) and turn > 28. and car.speed > 30.:
            desired = min(desired, 14.)
        if next_point is not None and distance(point, target) < .060:
            bend = abs(angle_diff_deg(bearing_deg(target, next_point), bearing_deg(points[index-1], target)))
            if bend > 45.:
                desired = min(desired, 20.)
        if stopping and target not in (CAMP_RAMP_CREST, CAMP_SOUTH_RAMP_CREST):
            desired = min(desired, max(9., (distance(point, target) - car.advance) * 480.))
        if backing and reverse_corrected and distance(point, target) <= .022:
            desired = min(desired, 6.)
        changes += await car.keys(aim, desired, reverse=backing)
        samples[band] += 1
        trace = getattr(game, "camp_drive_trace", None)
        if trace is not None:
            trace.append({"at": time.time(), "leg": leg.index, "waypoint": index, "position": point,
                              "heading": car.heading, "observed_heading": car.observed_heading,
                              "aim": aim, "kmh": car.speed, "target_kmh": desired,
                              "commanded_gear": "reverse" if backing else "forward", "keys": sorted(game.browser.input.held),
                              "turn_limits": car.turn_limits, "period": round(car.period, 3),
                              "frame_age": round(car.frame_age, 3), "yaw_rate": round(car.yaw_rate, 2),
                              **({"ramp": "south"} if south_ramp else {})})
        if now - last_log >= 1.4:
            game.ctx.log(f"营内 {leg.index}.{index}，车位 {point[0]:.3f},{point[1]:.3f}，车头 {car.heading:.0f}°，"
                         f"目标 {aim:.0f}°，仪表 {car.speed:.0f} km/h，按键 {sorted(game.browser.input.held)}")
            last_log = now
    return CruiseResult(leg_index=leg.index, from_name=leg.from_name, to_name=leg.to_name, terrain=leg.terrain,
                        position=car.position, pulses=changes, stuck_recoveries=recoveries, completed=True,
                        bridge_events=tuple(events), heading=car.heading, speed_samples=tuple(samples.items()),
                        stopped_map_verified=parking_checks > 0 or leg.end in BAY_LANES)


async def fail_parked_leg(car, leg, index, reason, *, code="overworld_v2_route_blocked"):
    # The caller has just braked and read a stationary world map.
    parked_map = car.game.last_parked_world_map[2]
    name = f"camp_circuit_blocked_{time.time_ns()}"
    scene = await car.game.capture_evidence(name, fresh=True, required=True)
    map_scene = await car.game.capture_evidence(name + "_map", frame=parked_map, required=True)
    raise TaskError(code, reason,
                    details={"leg_index": leg.index, "leg_name": f"{leg.from_name}->{leg.to_name}",
                             "waypoint_index": index, "position": car.position, "target": leg.points[index],
                             "map_pose": {"position": car.position, "heading": car.heading},
                             "evidence": scene, "map_evidence": map_scene})


async def drive_south_ramp_if_blocked(car, leg, error, retries):
    # drive_leg obtained a stopped world map before reporting a blocked road.
    # Only the last leg's failed west approach can enter the filmed southern lane.
    game = car.game
    fix = error.details.get("map_pose") or {}
    x, y = fix.get("position") or (0., 0.)
    if not (error.code == "overworld_v2_route_blocked" and leg.index == 17 and retries > 0
            and CAMP_RAMP_CREST in leg.points and 0 < error.details.get("waypoint_index", 0) <= leg.points.index(CAMP_RAMP_CREST)
            and .386 <= x <= .471 and .545 <= y <= .607
            and not any(stop["leg"] == 17 for stop in game.camp_waits)):
        raise error
    game.camp_ramp_detour = {"west_approach": error.details}
    game.ctx.log("西侧缓坡实测受阻，沿南侧土路绕至另一处水泥坡口")
    if x > .411:
        if not 38. <= car.heading <= 151.:
            raise error
        await back_to_clearance(car, 68. if y >= .569 else 135., axis=0, stop_at=.397)
    x, y = car.position
    if not (.375 <= x <= .418 and .545 <= y <= .628):
        raise error
    game.camp_ramp_detour["departure"] = {"position": car.position, "heading": car.heading}
    # A retreat from the barrel can already end on the southern dirt road.
    # Driving north to the first grass waypoint sent the car back toward the fence.
    entry = 1 if y >= .610 else 0
    if x >= .404 and y >= .622:
        entry = 2
    detour = replace(leg, points=(car.position, *CAMP_SOUTH_RAMP[entry:], leg.end))
    game.camp_ramp_detour["final_waypoint"] = len(detour.points) - 1
    return await drive_leg(car, detour, (), 1, True, retries)


async def cruise_circuit(game, legs, *, start_position, initial_heading, first_waypoint=1, max_stuck_retries=5, on_leg_done=None):
    source = VideoTileSource(game, capture_key="__nteCampDriving")
    source.set_extra_regions({"map": MINIMAP, "speed": METER}, include_combat=False)
    car = CampCar(game, source, start_position, initial_heading)
    game.camp_waits = []
    game.camp_ramp_detour = None
    results = []
    try:
        for i, leg in enumerate(legs):
            following = legs[i+1].points[1:4] if i+1 < len(legs) else ()
            try:
                result = await drive_leg(car, leg, following, first_waypoint if i == 0 else 1,
                                         not following, max_stuck_retries)
            except TaskError as error:
                if leg.index != 17 or following or error.code != "overworld_v2_route_blocked":
                    raise
                result = await drive_south_ramp_if_blocked(car, leg, error, max_stuck_retries)
            results.append(result)
            if on_leg_done:
                # Saving a checkpoint photo can outlast a control interval.
                # Even W alone carried the car from 9 to 43 km/h off the bridge.
                ctl = game.browser.input
                if ctl.held.intersection(("a", "d", "w", "s")):
                    await ctl.release()
                await on_leg_done(result)
    except TaskError as error:
        if car.waypoint is not None:
            leg, index = car.waypoint
            details = error.details
            for field, value in (("leg_index", leg.index), ("leg_name", f"{leg.from_name}->{leg.to_name}"),
                                 ("terrain", leg.terrain), ("waypoint_index", index), ("target", leg.points[index])):
                if details.get(field) is None:
                    details[field] = value
            if not details.get("map_pose"):
                # Keep the last driving estimate distinct from a stopped world-map fix.
                details["last_driving_pose"] = {"position": car.position, "heading": car.heading}
                if details.get("position") is None:
                    details["position"] = car.position
        raise
    finally:
        await game.browser.input.release()
        await source.close()
        game.camp_peak_speed = car.peak
    return results
