"""Patrol circuit definitions, terrain tags, speed profiles, and waypoint geometry helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Sequence

Point = tuple[float, float]
Terrain = Literal["road", "water_crossing", "courtyard"]
ROUTE_REVISION = "camp-red-20261130-13"
DEMO_CIRCUIT_REVISION = "camp-doorstep-20270101-55"
CAMP_SOUTHEAST_BAY = (.609, .659)
CAMP_SOUTHEAST_EXIT = (.610, .583)
CAMP_NORTHEAST_BAY = (.661, .447)
# The manual replay stopped on the approach at 05:45, selected R at the
# wooden crates at 05:49 and backed past the bend sign to the fenced lane.
CAMP_NORTHWEST_APPROACH = (.454, .402)
CAMP_NORTHWEST_PIVOT = (.412, .398)
CAMP_NORTHWEST_BAY = (.427, .352)
# Three completed west-row drives passed east of the sign before turning west.
CAMP_NORTHWEST_EXIT = (.447, .390)
CAMP_RAMP_TURN = (.394, .577)
CAMP_RAMP_CREST = (.477, .576)
# Centre the entire climb between the west rubble and the east drum.
CAMP_SOUTH_RAMP_CREST = (.543, .603)
CAMP_SOUTH_ROCK_OUTSIDE = (.439, .658)
CAMP_SOUTH_ROCK_EXIT = (.458, .660)
# The southern opening is visible on the left at 05:04 in the demonstration.
# Follow the dirt lane around the raised platform and approach the opening facing north.
# Follow the dirt past the brick corner at (.492,.661), then finish turning
# before the slope. Further south, the building and utility pole obstruct the arc.
# Clear the west rubble with the rear axle before turning onto the slab.
CAMP_SOUTH_RAMP_TURN = (.516,.643)
CAMP_SOUTH_RAMP_BEND = ((.474,.653), (.493,.645), CAMP_SOUTH_RAMP_TURN, (.525,.643),
                        (.531,.642), (.534,.641), (.542,.640))
CAMP_SOUTH_RAMP_STRAIGHT = ((.543,.635), (.543,.622), CAMP_SOUTH_RAMP_CREST)
CAMP_SOUTH_RAMP = ((.391,.597), (.406,.623), (.422,.653), CAMP_SOUTH_ROCK_OUTSIDE, CAMP_SOUTH_ROCK_EXIT,
                   *CAMP_SOUTH_RAMP_BEND, *CAMP_SOUTH_RAMP_STRAIGHT,
                   (.542,.582), (.532,.561), (.516,.540), (.503,.525))
# Nose directions during the three intentional reverses at 05:10, 05:30 and 05:49.
CAMP_REVERSE_BAYS = {CAMP_SOUTHEAST_BAY: 348., CAMP_NORTHEAST_BAY: 281., CAMP_NORTHWEST_BAY: 188.}

# In-camp forward taps. Steering can outlast the accelerator.
PATROL_GAS_TAP = .10
PATROL_TURN_GAS_TAP = .08
PATROL_BRAKE_RELEASE_SEC = .80


def atlas(x: float, y: float) -> Point:
    """Translate north-up reference atlas pixels into normalized world-map fractions."""
    return ((x - 41) / 618, (y - 38) / 618)


GATE: Point = atlas(362, 647)
INNER_FORK: Point = atlas(351, 619)
# Camp & adjacent road near 大耳鼠盘山公路 (south approach below the training ground gate).
CAMP_ENTRY_ROAD: Point = atlas(362, 710)


# South access road digitized from the north-up survey, in the same camp coordinate system.
SOUTH_APPROACH = ((.273,1.54), (.300,1.45), (.352,1.38), (.449,1.34),
                  (.521,1.27), (.546,1.18), (.532,1.10), (.518,1.045),
                  (.517,1.018), GATE)
# Approximate search windows for the visible gray straight just outside the doorway.
GATE_STRAIGHT_CENTERS = ((.5218, 1.075), (.5174, 1.055), (.5160, 1.035), (.5135, 1.015))


@dataclass(frozen=True)
class SpeedProfile:
    """Pulse-throttle duty cycle parameters for a route leg."""

    cruise_throttle_sec: float
    cruise_coast_sec: float
    steer_gain: float = 1.0

    @property
    def cycle_sec(self) -> float:
        return self.cruise_throttle_sec + self.cruise_coast_sec


@dataclass(frozen=True)
class RouteLeg:
    """Single patrol leg with terrain classification, speed profile, and atlas waypoints."""

    index: int
    from_name: str
    to_name: str
    terrain: Terrain
    points: tuple[Point, ...]
    speed_profile: SpeedProfile

    @property
    def start(self) -> Point:
        return self.points[0]

    @property
    def end(self) -> Point:
        return self.points[-1]

    @property
    def length(self) -> float:
        return sum(distance(a, b) for a, b in zip(self.points, self.points[1:]))

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "from": self.from_name,
            "to": self.to_name,
            "terrain": self.terrain,
            "points": [list(p) for p in self.points],
            "length": round(self.length, 5),
            "speed_profile": {
                "cruise_throttle_sec": self.speed_profile.cruise_throttle_sec,
                "cruise_coast_sec": self.speed_profile.cruise_coast_sec,
                "steer_gain": self.speed_profile.steer_gain,
            },
        }


# Ordered centerlines in north-up atlas pixels. The left fork remains part of
# the approach to the central buildings; the old western perimeter is omitted.
MAIN_ROUTE: tuple[tuple[str, Terrain, tuple[tuple[int, int], ...]], ...] = (
    ("营房西侧南口", "road", (
        (351, 619), (324, 603), (315, 589), (314, 558), (310, 554),
        (302, 539), (281, 521), (255, 510), (230, 497),
    )),
    ("营房西北路口", "road", (
        (231, 476), (205, 418), (203, 395), (211, 319), (225, 251), (245, 230), (264, 220),
    )),
    ("北侧横切入口", "road", (
        (286, 213), (315, 210), (333, 202), (365, 181), (383, 199), (407, 204),
    )),
    ("东北斜桥前弯", "water_crossing", ((453, 190), (479, 188), (503, 188), (530, 166))),
    ("东北斜桥东岸", "road", ((552, 198), (565, 225), (583, 260), (596, 287), (601, 302))),
    ("东南桥东口", "road", (
        (607, 332), (605, 340), (607, 367), (608, 393), (592, 432),
        (583, 459), (572, 470), (558, 476),
    )),
    ("东南桥西口", "road", ((551, 479), (516, 480), (476, 482), (471, 480))),
    ("中央南入口", "road", (
        (444, 482), (423, 493), (392, 495), (378, 502), (371, 507), (353, 522),
        (333, 530), (327, 530), (324, 527), (324, 512), (329, 510),
    )),
    ("中央东南排", "courtyard", (
        (324, 506), (323, 462), (323, 453), (331, 447), (354, 440),
        (391, 437), (405, 431), (417, 425),
    )),
    ("中央东北角", "courtyard", (
        (418, 395), (422, 370), (421, 319), (421, 309), (416, 303),
    )),
    ("中央西北角", "courtyard", (
        (341, 291), (305, 279),
    )),
    ("中央西排", "courtyard", (
        (300, 285), (288, 319), (287, 329), (289, 366), (279, 412),
    )),
    ("中央内院", "courtyard", (
        (315, 411), (323, 395), (334, 396), (356, 397), (356, 351),
    )),
)

NORTHEAST_BRIDGE_ENTRY = atlas(565, 225)
CAMP_NORTHEAST_BRIDGE_STOP = (.860, .307)
NORTHEAST_BRIDGE_EXIT = atlas(601, 302)
NORTHEAST_BRIDGE_DECK = {NORTHEAST_BRIDGE_ENTRY, atlas(583, 260), atlas(596, 287), NORTHEAST_BRIDGE_EXIT}
SOUTHEAST_BRIDGE_ENTRY = atlas(551, 479)
SOUTHEAST_BRIDGE_EXIT = atlas(471, 480)
SOUTHEAST_BRIDGE_DECK = {SOUTHEAST_BRIDGE_ENTRY, atlas(516, 480), atlas(476, 482), SOUTHEAST_BRIDGE_EXIT}
BRIDGE_MARKERS = {
    NORTHEAST_BRIDGE_ENTRY: "东北斜桥入口",
    NORTHEAST_BRIDGE_EXIT: "东北斜桥驶出",
    SOUTHEAST_BRIDGE_ENTRY: "东南桥东端入口",
    SOUTHEAST_BRIDGE_EXIT: "东南桥西端驶出",
}
CAMP_BRIDGE_MARKERS = {
    (CAMP_NORTHEAST_BRIDGE_STOP if point == NORTHEAST_BRIDGE_ENTRY else point): label
    for point, label in BRIDGE_MARKERS.items()
}
BRIDGE_EXITS = {NORTHEAST_BRIDGE_EXIT, SOUTHEAST_BRIDGE_EXIT}
NORTHEAST_BRIDGE_APPROACH = atlas(552, 198)
NORTHEAST_INNER_BANK_TURN = atlas(530, 166)
SOUTHEAST_BRIDGE_APPROACH = atlas(558, 476)
COURTYARD_RAMP = atlas(334, 396)
COURTYARD_RAMP_FOOT = atlas(315, 411)
COURTYARD_RAMP_SLOPE = atlas(323, 395)
COURTYARD_PARK = atlas(356, 351)
COURTYARD_EASTBOUND_TURN = atlas(354, 440)
COURTYARD_NORTHBOUND_ENTRY = atlas(418, 395)
COURTYARD_NORTHEAST_APPROACH = atlas(421, 319)
BRIDGE_POINTS = NORTHEAST_BRIDGE_DECK | SOUTHEAST_BRIDGE_DECK | {CAMP_NORTHEAST_BRIDGE_STOP}
EAST_BANK_BRIDGE_TURN = atlas(583, 459)
CENTRAL_SOUTH_TURN = atlas(324, 527)
EAST_BANK_GUIDE = atlas(572, 470)
SOUTHEAST_APPROACH = {EAST_BANK_GUIDE, SOUTHEAST_BRIDGE_APPROACH}
CAMP_EAST_BANK_GUIDE = atlas(570, 476)
SHALLOW_WATER_EXIT = atlas(479, 188)


def shallow_bank_recovery(position: Point) -> bool:
    x, y = position
    return .695 <= x <= .738 and .266 <= y <= .307


WEST_CONNECTOR = {
    atlas(231, 476), atlas(205, 418), atlas(203, 395), atlas(211, 319),
}
NORTH_CONNECTOR_TURN = {atlas(333, 202), atlas(365, 181), atlas(383, 199)}
NARROW_ROAD_POINTS = SOUTHEAST_APPROACH | WEST_CONNECTOR | NORTH_CONNECTOR_TURN | {
    atlas(453, 190), SHALLOW_WATER_EXIT,  # Straight approach into the inner bank before turning onto the bridge.
    NORTHEAST_BRIDGE_APPROACH,
    CENTRAL_SOUTH_TURN, atlas(324, 512), atlas(329, 510), COURTYARD_RAMP_FOOT, COURTYARD_RAMP_SLOPE, COURTYARD_RAMP,
}


def speed_profile_for_terrain(
    terrain: Terrain,
    *,
    cruise_throttle_sec: float = 0.28,
    cruise_coast_sec: float = 0.22,
) -> SpeedProfile:
    """Derive a terrain-adapted pulse-throttle profile from base cruise settings."""
    if terrain == "water_crossing":
        return SpeedProfile(
            cruise_throttle_sec=round(min(0.65, cruise_throttle_sec * 1.30), 3),
            cruise_coast_sec=round(max(0.08, cruise_coast_sec * 0.65), 3),
            steer_gain=0.85,
        )
    if terrain == "courtyard":
        return SpeedProfile(
            cruise_throttle_sec=round(max(0.14, cruise_throttle_sec * 0.80), 3),
            cruise_coast_sec=round(min(0.50, cruise_coast_sec * 1.18), 3),
            steer_gain=1.15,
        )
    return SpeedProfile(
        cruise_throttle_sec=round(cruise_throttle_sec, 3),
        cruise_coast_sec=round(cruise_coast_sec, 3),
        steer_gain=1.0,
    )


def build_route(
    *,
    include_northwest: bool = False,
    cruise_throttle_sec: float = 0.28,
    cruise_coast_sec: float = 0.22,
) -> list[RouteLeg]:
    """Build the current route. Older callers may still pass include_northwest."""
    start_name = "南门"
    start_point = GATE
    legs: list[RouteLeg] = []
    for index, (end_name, terrain, bends) in enumerate(MAIN_ROUTE, start=1):
        points = (start_point, *(atlas(x, y) for x, y in bends))
        profile = speed_profile_for_terrain(
            terrain,
            cruise_throttle_sec=cruise_throttle_sec,
            cruise_coast_sec=cruise_coast_sec,
        )
        legs.append(
            RouteLeg(
                index=index,
                from_name=start_name,
                to_name=end_name,
                terrain=terrain,
                points=points,
                speed_profile=profile,
            )
        )
        start_name = end_name
        start_point = points[-1]
    return legs


def build_demo_route(*, cruise_throttle_sec=.28, cruise_coast_sec=.22) -> list[RouteLeg]:
    from .parking import DOORSTEP

    original = build_route(cruise_throttle_sec=cruise_throttle_sec, cruise_coast_sec=cruise_coast_sec)
    legs = []

    def add(label, points, terrain="road"):
        start = legs[-1].end if legs else DOORSTEP.point
        name = legs[-1].to_name if legs else "示范门口"
        speed = speed_profile_for_terrain(terrain, cruise_throttle_sec=cruise_throttle_sec, cruise_coast_sec=cruise_coast_sec)
        legs.append(RouteLeg(len(legs) + 1, name, label, terrain, (start, *points), speed))

    def road(label, pixels):
        # Actual gray road inside the 561 px camp square of police_camp_road_map.png.
        add(label, [(x / 561., y / 561.) for x, y in pixels])

    # Follow the centre of the left fork before the line of poles.
    add("西南岔口", [(.505, .935), (.468, .916), (.445, .892), *original[0].points[4:-1], (.305, .747)])
    # Round the first lamppost on its north side before the westbound straight.
    # Pass east of the next lamp, then turn west below the stack of crates.
    road("西南营房外侧", ((148, 444), (140, 462), (127, 479), (113, 482), (89, 476),
                        (80, 471), (79, 448), (77, 436)))
    road("西侧外环路口", ((62, 436), (33, 419), (35, 395), (23, 378), (23, 370), (32, 361),
                        (30, 335), (38, 325), (37, 306), (31, 298), (34, 265), (38, 256), (58, 236)))
    road("北侧外环顶端", ((40, 198), (37, 164), (44, 146), (59, 130), (60, 100), (62, 81),
                        (98, 86), (124, 72), (167, 68), (198, 56), (241, 51), (282, 50),
                        (308, 50), (322, 56), (332, 66)))
    # Take the northern dirt lane around the mound at (.500, .207).
    road("北路向西折返", ((331, 81), (304, 104), (286, 104), (272, 105), (248, 109),
                        (236, 103), (213, 108), (198, 99), (175, 99), (130, 109)))
    # Turn south on the grey road before reaching the sloping west verge.
    # Keep the inner guides west of the rocks at (.178,.300) and (.161,.355).
    # Descend on the dirt before crossing the bank. Round the island north of the drums.
    road("西侧内环低口", ((121, 111), (114, 116), (106, 127), (95, 144), (85, 160), (83, 175), (82, 192), (81, 234),
                        (79, 250), (75, 284), (98, 304), (105, 317), (112, 320)))
    # Stay on the west half of the dirt road past the arrow sign and raised east verge.
    road("北侧浅滩入口", ((125, 314), (145, 309), (150, 282), (153, 252), (160, 224), (164, 204),
                        (163, 191), (191, 167), (221, 157), (252, 154), (288, 129), (322, 152), (328, 160)))
    # The 03:21–03:58 video crosses the shallows eastward, then bends southeast
    # on the high bank. The northern tip of the sketch is above the filmed turn.
    add("东北斜桥前弯", [(.627,.262), (.674,.237), (.713,.236), (.752,.240),
                         (.776,.241), (.798,.244)], "water_crossing")
    # The demonstration stopped on the painted bridge deck to the left of the
    # traffic drums. Rounds 4 and 6 hit the right-hand stack near (.848,.313).
    add("东北斜桥东岸", [(.830,.252), CAMP_NORTHEAST_BRIDGE_STOP, *original[4].points[3:]])
    # The platforms at (.911,.508) project into the west half of the road.
    east, bridge = original[5:7]
    # Turn west level with the bridge mouth, clear of the north rail.
    add(east.to_name, [east.points[1], (.924,.489), (.923,.532), *east.points[4:7],
                       CAMP_EAST_BANK_GUIDE, SOUTHEAST_BRIDGE_APPROACH], east.terrain)
    add(bridge.to_name, bridge.points[1:], bridge.terrain)
    # Both clear passes entered this gate facing 1–4° on the painted lane.
    # The old final eastward kink pointed the car 51° into the right fence.
    south = original[7]
    # Approach the stop along the outer dirt arc to leave room to turn north.
    add(south.to_name, [*south.points[1:6], (.505,.787), *south.points[7:9],
                        (.457,.790), (.456,.777), (.459,.757)], south.terrain)
    # Clear the projecting red wall before steering east. The player turned
    # from north through 25°, 38° and 66°, then used the straight at ~82°.
    add("中央东南排", [(.460,.745), (.461,.717), (.461,.694), (.463,.675), (.471,.659),
                     (.481,.651), (.497,.644), (.519,.642), (.545,.642), (.566,.642),
                     (.590,.642), (.602,.635), (.602,.617),
                     CAMP_SOUTHEAST_BAY], "courtyard")
    # Pass the red building on the dirt between the left rubble (.604,.451)
    # and the right verge (.624,.460). Turn west only after clearing both.
    add("中央东北角", [CAMP_SOUTHEAST_EXIT, (.610,.552), (.613,.498), (.6118,.472), (.6165,.443),
                     (.612,.430), (.603,.430), CAMP_NORTHEAST_BAY], "courtyard")
    # Leaving the reverse bay, the demonstration stayed on the right half of
    # the westbound dirt lane until the rubble and wooden post were behind it.
    add("中央西北角", [(.648,.444), (.635,.440), (.621,.436), (.606,.432),
                     (.588,.427), (.560,.422), (.508,.414),
                     # Stay on the dirt south of the bend sign before turning at the crates.
                     CAMP_NORTHWEST_APPROACH, (.436,.402), (.425,.401), (.417,.400),
                     CAMP_NORTHWEST_PIVOT, CAMP_NORTHWEST_BAY], "courtyard")
    # Keep the sign bypass, then pass west of the pole at (.404,.449).
    # Return to the center of the dirt lane before the south turn.
    add("中央西排", [CAMP_NORTHWEST_EXIT, (.426,.402), (.412,.416), (.399,.430), (.389,.448), (.389,.471),
                    (.390,.495), (.391,.519), (.393,.541), (.395,.561), CAMP_RAMP_TURN], "courtyard")
    add("南侧水泥坡及中央停车位", [*CAMP_SOUTH_RAMP, (.49757,.50243)], "courtyard")
    return legs


def south_exit_leg(legs: Sequence[RouteLeg]) -> RouteLeg:
    """Retrace the interior lanes to the southern junction and take the gate branch."""
    entry = next(i for i, leg in enumerate(legs) if leg.from_name == "中央南入口")
    points = [legs[-1].end]
    for leg in reversed(legs[entry:]):
        points.extend(reversed(leg.points[:-1]))
    # The southern junction joins the outgoing driveway at the first left branch.
    points.extend((atlas(324, 527), atlas(324, 537), atlas(314, 550)))
    points.extend(atlas(*p) for p in ((314, 558), (315, 589), (324, 603), (351, 619)))
    points.extend((GATE, SOUTH_APPROACH[-3], SOUTH_APPROACH[-4]))
    return RouteLeg(legs[-1].index + 1, legs[-1].to_name, "南门外土路", "road",
                    tuple(points), legs[0].speed_profile)


def distance(a: Point, b: Point) -> float:
    """Euclidean distance between two atlas coordinates."""
    return math.hypot(b[0] - a[0], b[1] - a[1])


def bearing_rad(a: Point, b: Point) -> float:
    """North-up bearing in radians from `a` to `b` (0 = North, +pi/2 = East)."""
    return math.atan2(b[0] - a[0], -(b[1] - a[1]))


def bearing_deg(a: Point, b: Point) -> float:
    """North-up bearing in degrees in (-180, 180] from `a` to `b`."""
    deg = math.degrees(bearing_rad(a, b))
    return ((deg + 180.0) % 360.0) - 180.0


def angle_diff_deg(target_deg: float, current_deg: float) -> float:
    """Signed shortest angular offset in [-180, 180] from `current_deg` to `target_deg`."""
    return ((target_deg - current_deg + 180.0) % 360.0) - 180.0


def segment_progress(point: Point, start: Point, end: Point) -> dict:
    """Project `point` onto segment `start -> end` and report progress and deviation."""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        dist = distance(point, start)
        return {
            "t_raw": 0.0,
            "t_clamped": 0.0,
            "closest": start,
            "deviation": dist,
            "remaining": dist,
        }
    t_raw = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / seg_len_sq
    t_clamped = max(0.0, min(1.0, t_raw))
    closest = (start[0] + dx * t_clamped, start[1] + dy * t_clamped)
    return {
        "t_raw": t_raw,
        "t_clamped": t_clamped,
        "closest": closest,
        "deviation": distance(point, closest),
        "remaining": distance(point, end),
    }


def path_progress(point: Point, waypoints: Sequence[Point]) -> dict:
    """Locate `point` along a polyline of waypoints and compute remaining distance."""
    if len(waypoints) < 2:
        dist = distance(point, waypoints[0]) if waypoints else 0.0
        return {
            "segment_index": 0,
            "t": 0.0,
            "closest": waypoints[0] if waypoints else point,
            "deviation": dist,
            "completed_length": 0.0,
            "remaining_length": dist,
            "total_length": 0.0,
            "fraction": 1.0 if not waypoints else 0.0,
        }
    seg_lengths = [distance(a, b) for a, b in zip(waypoints, waypoints[1:])]
    total_length = sum(seg_lengths)
    best_index = 0
    best_proj = None
    for idx, (a, b) in enumerate(zip(waypoints, waypoints[1:])):
        proj = segment_progress(point, a, b)
        if best_proj is None or proj["deviation"] < best_proj["deviation"]:
            best_proj = proj
            best_index = idx
    assert best_proj is not None
    completed = sum(seg_lengths[:best_index]) + seg_lengths[best_index] * best_proj["t_clamped"]
    remaining = max(0.0, total_length - completed)
    fraction = completed / total_length if total_length > 1e-12 else 1.0
    return {
        "segment_index": best_index,
        "t": best_proj["t_clamped"],
        "closest": best_proj["closest"],
        "deviation": best_proj["deviation"],
        "completed_length": completed,
        "remaining_length": remaining,
        "total_length": total_length,
        "fraction": fraction,
    }


def is_stalled(samples: Sequence[Point], *, min_displacement: float = 0.0025) -> bool:
    """Return True when recent position samples show total net displacement below threshold."""
    if len(samples) < 2:
        return False
    net = distance(samples[0], samples[-1])
    path_span = max(distance(samples[0], p) for p in samples[1:])
    return net < min_displacement and path_span < min_displacement * 1.5
