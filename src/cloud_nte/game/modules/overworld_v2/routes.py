"""Patrol circuit definitions, terrain tags, speed profiles, and waypoint geometry helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Sequence

Point = tuple[float, float]
Terrain = Literal["road", "water_crossing", "courtyard"]


def atlas(x: float, y: float) -> Point:
    """Translate north-up reference atlas pixels into normalized world-map fractions."""
    return ((x - 41) / 618, (y - 38) / 618)


GATE: Point = atlas(362, 647)
# Camp & adjacent road near 大耳鼠盘山公路 (south approach below the training ground gate).
CAMP_ENTRY_ROAD: Point = atlas(362, 710)


# South access road digitized from the north-up survey, in the same camp coordinate system.
SOUTH_APPROACH = ((.273,1.54), (.300,1.45), (.352,1.38), (.433,1.34),
                  (.491,1.27), (.540,1.19), (.535,1.11), GATE)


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


# Blue main route (1 -> 7, 14 legs) in north-up atlas pixels.
# Leg 6 (北侧过河口 -> 东北岸) crosses the shallow water east of the north crossing.
MAIN_ROUTE: tuple[tuple[str, Terrain, tuple[tuple[int, int], ...]], ...] = (
    ("西南营房", "road", (
        (354, 621), (361, 608), (331, 600), (318, 554), (317, 517),
        (290, 507), (254, 493), (227, 494), (231, 534), (234, 567),
        (227, 581), (187, 584), (157, 598),
    )),
    ("西侧营道", "road", (
        (142, 565), (131, 540), (126, 519), (113, 501), (101, 497),
        (84, 494), (73, 484), (73, 454), (82, 421), (88, 382),
    )),
    ("西北外环", "road", (
        (84, 363), (86, 345), (93, 327), (92, 314), (80, 287),
        (76, 268), (76, 240), (82, 220), (99, 197), (107, 176),
        (111, 147),
    )),
    ("北环高点", "road", (
        (136, 139), (161, 129), (195, 121), (224, 113), (260, 107),
        (297, 101), (334, 96), (356, 95),
    )),
    ("北侧过河口", "road", (
        (386, 99), (402, 105), (409, 115), (409, 126), (402, 136),
        (384, 152), (366, 168), (363, 183), (363, 195), (371, 201),
        (388, 200), (406, 195),
    )),
    ("东北岸", "water_crossing", (
        (431, 193), (459, 191), (484, 185), (501, 185),
    )),
    ("东岸弯道", "road", (
        (515, 185), (534, 190), (546, 197), (558, 211), (570, 233),
        (581, 255), (596, 281), (603, 312), (606, 344), (606, 359),
    )),
    ("东南桥头", "road", (
        (601, 374), (596, 404), (584, 429), (570, 451), (558, 468),
        (547, 476),
    )),
    ("中央南入口", "road", (
        (516, 477), (478, 477), (444, 483), (412, 489), (394, 495),
        (371, 509), (351, 515), (336, 512), (321, 505), (319, 483),
        (319, 463),
    )),
    ("中央东南排", "courtyard", (
        (340, 462), (358, 450), (379, 437), (393, 435), (411, 441),
        (432, 452),
    )),
    ("中央东北角", "courtyard", (
        (423, 433), (413, 412), (413, 400), (428, 383), (446, 371),
        (455, 362), (455, 341), (453, 318), (438, 306), (419, 289),
        (409, 273), (400, 263),
    )),
    ("中央西北角", "courtyard", (
        (383, 261), (373, 258), (345, 258), (323, 259), (311, 262),
        (299, 275), (287, 263), (276, 257), (264, 259), (254, 269),
    )),
    ("中央西排", "courtyard", (
        (253, 282), (254, 311), (254, 337), (252, 357), (252, 378),
        (253, 388), (263, 399), (281, 401), (302, 402),
    )),
    ("中央内院", "courtyard", (
        (306, 391), (311, 378), (314, 364), (324, 355), (341, 353),
        (358, 356), (367, 362), (370, 374), (359, 382), (343, 389),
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
