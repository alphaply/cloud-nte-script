"""Patrol circuit definitions, terrain tags, speed profiles, and waypoint geometry helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Sequence

Point = tuple[float, float]
Terrain = Literal["road", "water_crossing", "courtyard"]

# In-camp forward taps. Steering can outlast the accelerator.
PATROL_GAS_TAP = .10
PATROL_TURN_GAS_TAP = .08


def atlas(x: float, y: float) -> Point:
    """Translate north-up reference atlas pixels into normalized world-map fractions."""
    return ((x - 41) / 618, (y - 38) / 618)


GATE: Point = atlas(362, 647)
INNER_FORK: Point = atlas(351, 619)
# Camp & adjacent road near 大耳鼠盘山公路 (south approach below the training ground gate).
CAMP_ENTRY_ROAD: Point = atlas(362, 710)


# South access road digitized from the north-up survey, in the same camp coordinate system.
SOUTH_APPROACH = ((.273,1.54), (.300,1.45), (.352,1.38), (.449,1.34),
                  (.521,1.27), (.546,1.18), (.530,1.10), (.513,1.045),
                  (.506,1.018), GATE)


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


# Surveyed route from the gate through its first fork, in north-up atlas pixels.
# Keep the northern return loop in order: the west junction is visited twice.
MAIN_ROUTE: tuple[tuple[str, Terrain, tuple[tuple[int, int], ...]], ...] = (
    ("西南营房", "road", (
        (351, 619), (324, 603), (315, 589), (314, 558), (310, 554), (281, 522),
        (240, 502), (235, 498), (229, 498), (204, 527), (204, 533),
        (194, 553), (171, 570), (154, 562), (143, 565),
        (131, 559), (121, 516), (120, 504), (119, 479), (116, 436),
        (101, 434), (80, 429),
    )),
    ("西侧营道", "road", (
        (77, 416), (79, 402), (85, 394), (84, 377), (75, 366),
        (76, 351), (83, 330), (99, 304), (104, 299),
    )),
    ("西北外环", "road", (
        (104, 292), (95, 279), (85, 254), (82, 236), (82, 223),
        (87, 205), (95, 192), (106, 174), (107, 163), (109, 143),
        (115, 133), (141, 130),
    )),
    ("北环高点", "road", (
        (155, 130), (170, 120), (185, 117), (215, 114), (230, 111),
        (260, 100), (275, 98), (302, 96), (350, 93), (380, 94),
        (395, 99), (405, 106), (411, 116), (406, 130), (392, 145),
    )),
    ("北侧过河口", "road", (
        (380, 153), (372, 162), (364, 156), (354, 153), (346, 154),
        (332, 160), (320, 161), (308, 156), (297, 154), (284, 157),
        (276, 155), (268, 151), (252, 147), (236, 147), (220, 152),
        (196, 159), (177, 165), (164, 172), (148, 195), (139, 215),
        (136, 245), (131, 265), (126, 287),
        (127, 294), (124, 299), (128, 306), (128, 317), (124, 329), (124, 341),
        (126, 350), (151, 373), (156, 389), (160, 394), (159, 409),
        (164, 415), (186, 425), (195, 425), (202, 426), (204, 424), (202, 385),
        (202, 372), (210, 349), (212, 324), (213, 315), (221, 295),
        (224, 278), (224, 251), (230, 248), (229, 243), (251, 221),
        (259, 220), (264, 216), (273, 217), (290, 210), (316, 209),
        (329, 202), (345, 188), (352, 187), (356, 181), (365, 181),
        (384, 200), (398, 207), (407, 204),
    )),
    ("东北岸", "water_crossing", (
        (464, 196), (518, 177),
    )),
    ("东岸弯道", "road", (
        (546, 189), (560, 225), (578, 260), (596, 292), (601, 302),
        (607, 332), (605, 340), (613, 356), (615, 372), (614, 392),
        (607, 397), (608, 405), (592, 432),
    )),
    ("东南桥头", "road", (
        (583, 459), (572, 470), (564, 470), (558, 476),
    )),
    ("中央南入口", "road", (
        (551, 479), (516, 480), (476, 482), (471, 480), (444, 482),
        (423, 493), (392, 495), (378, 502), (371, 507), (353, 522),
        (333, 530), (327, 530), (324, 527), (324, 512), (329, 510),
    )),
    ("中央东南排", "courtyard", (
        (324, 506), (323, 462), (323, 453), (331, 447), (354, 440),
        (391, 437), (405, 431), (411, 425), (417, 425),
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
        (311, 401), (334, 396), (356, 397), (356, 351),
    )),
)

# Optional yellow northwest extension (8, 2 legs).
NORTHWEST_EXTENSION: tuple[tuple[str, Terrain, tuple[tuple[int, int], ...]], ...] = (
    ("中央内街北口", "courtyard", (
        (356, 385), (371, 377), (380, 366), (387, 347), (390, 335),
        (396, 326), (398, 312), (397, 296), (388, 292), (354, 292),
        (337, 291), (319, 284), (304, 274), (291, 259),
    )),
    ("西北内侧末点", "road", (
        (284, 246), (278, 228), (272, 222), (263, 220), (239, 221),
        (216, 221), (206, 224), (201, 232), (203, 242), (211, 255),
        (220, 266), (216, 271), (192, 271), (165, 276), (141, 279),
        (131, 278), (129, 270), (129, 255), (133, 236), (136, 219),
        (143, 207),
    )),
)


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
    """Build the ordered patrol route legs starting from 南门 (GATE)."""
    itinerary = MAIN_ROUTE + NORTHWEST_EXTENSION if include_northwest else MAIN_ROUTE
    start_name = "南门"
    start_point = GATE
    legs: list[RouteLeg] = []
    for index, (end_name, terrain, bends) in enumerate(itinerary, start=1):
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


def south_exit_leg(legs: Sequence[RouteLeg]) -> RouteLeg:
    """Retrace the interior lanes to the southern junction and take the gate branch."""
    entry = next(i for i, leg in enumerate(legs) if leg.from_name == "中央南入口")
    points = [legs[-1].end]
    for leg in reversed(legs[entry:]):
        points.extend(reversed(leg.points[:-1]))
    # The southern junction joins the outgoing driveway at the first left branch.
    points.extend((atlas(324, 513), atlas(324, 537)))
    entry_bends = MAIN_ROUTE[0][2]
    junction = entry_bends.index((310, 554))
    points.extend(atlas(*p) for p in reversed(entry_bends[:junction + 1]))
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
