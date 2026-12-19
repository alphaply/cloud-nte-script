"""Read dashboard speed, measure motion between fresh poses, and log control phases."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

from .routes import Point, angle_diff_deg, distance
from .vision import _scene_template, patrol_speed_kmh


def control_lead(speed, period, frame_age, units_per_kmh_second):
    """Travel during frame latency and the average half-cycle to the next sample."""
    return min(.008, speed * units_per_kmh_second * (.5 * period + max(0., frame_age)))


class ImpactPause:
    """Coast through a sudden impact instead of pushing under a falling trunk."""

    def __init__(self):
        self.samples = deque()
        self.until = 0.

    def coasting(self, now, kmh, *, braking):
        if braking:
            self.samples.clear()
        if now < self.until:
            return True
        if braking or kmh is None:
            return False
        while self.samples and now - self.samples[0][0] > 1.:
            self.samples.popleft()
        if any(speed - kmh >= 15 for _, speed in self.samples):
            self.samples.clear()
            self.until = now + 1.2
            return True
        self.samples.append((now, kmh))
        return False


def dashboard_kmh(pixels, band: str) -> int | None:
    if band not in ("20+", "unknown"):
        return patrol_speed_kmh(pixels, band)
    gray = cv2.cvtColor(pixels[944:998, 900:997], cv2.COLOR_BGR2GRAY)
    ink = (gray >= 213).astype(np.uint8)
    components = cv2.connectedComponentsWithStats(ink)[2][1:]
    templates = np.split(_scene_template("police_speed_unit_digits.png") > 0, 10, axis=1)
    values = {}
    for x, y, width, height, area in components:
        if not (4 <= width <= 35 and 24 <= height <= 47 and area >= 65):
            continue
        column = 0 if x < 30 else 1 if x < 64 else 2
        glyph = cv2.resize(ink[y:y + height, x:x + width].astype(np.float32), (13, 21),
                           interpolation=cv2.INTER_AREA) >= .5
        scores = [2 * np.count_nonzero(glyph & digit) / (glyph.sum() + digit.sum()) for digit in templates]
        best, next_best = sorted(range(10), key=scores.__getitem__, reverse=True)[:2]
        if column in values or scores[best] < .86 or scores[best] - scores[next_best] < .025:
            return None
        values[column] = best
    if sorted(values) not in ([1, 2], [0, 1, 2]):
        return None
    speed = sum(value * 10 ** (2 - column) for column, value in values.items())
    # Sunlit ground can hide the unit while both lit digits are clear.
    return speed if speed >= (10 if band == "unknown" else 20) else None


@dataclass(frozen=True, slots=True)
class SpeedSample:
    at: float
    point: Point | None
    heading: float | None
    band: str
    kmh: int | None = None


class LongitudinalMotion:
    def __init__(self, brake_decelerations=None):
        self.sample: SpeedSample | None = None
        self.last_dashboard: SpeedSample | None = None
        self.last_pose: SpeedSample | None = None
        self.rate: float | None = None
        self.interval: float | None = None
        self.segments = []
        self.brake_decelerations = brake_decelerations if brake_decelerations is not None else []

    def observe(self, sample: SpeedSample) -> None:
        if self.sample is not None and sample.at <= self.sample.at:
            return
        self.sample = sample
        if sample.band != "unknown":
            self.last_dashboard = sample
        self.rate = self.interval = None
        if sample.point is None or sample.heading is None:
            return
        previous = self.last_pose
        self.last_pose = sample
        if previous is None or previous.point is None or previous.heading is None:
            return
        dt = sample.at - previous.at
        distance_moved = distance(previous.point, sample.point)
        delta = angle_diff_deg(sample.heading, previous.heading)
        if not .04 <= dt <= 1.0 or distance_moved > .075 or abs(delta) > 45.:
            return
        heading = math.radians(previous.heading + delta / 2)
        dx, dy = (b - a for a, b in zip(previous.point, sample.point))
        along = dx * math.sin(heading) - dy * math.cos(heading)
        cross = dx * math.cos(heading) + dy * math.sin(heading)
        if abs(cross) <= max(.007, .6 * abs(along)):
            self.rate, self.interval = along / dt, dt

    def control_sample(self, current: SpeedSample) -> SpeedSample:
        recent = self.last_dashboard
        if (current.band == "unknown" and recent is not None
                and 0. <= current.at - recent.at <= 1.1):
            if recent.band != "zero" or self.rate is None or self.rate < .006:
                return SpeedSample(current.at, current.point, current.heading, recent.band, recent.kmh)
        return current

    def braking_lead(self) -> float:
        """Reserve observation lag and the distance traveled under braking."""
        if self.rate is None or self.interval is None:
            return 0.
        speed = max(0., self.rate)
        recent = self.brake_decelerations[-4:]
        deceleration = min(recent) if len(recent) >= 2 else min([.080, *recent])
        lag = .15 + min(.35, self.interval)
        return min(.035, speed * lag + speed**2 / (2 * deceleration))

    def record(self, mode, started, ended, before, after, *, start_speed=None, end_speed=None,
               start_rate=None, end_rate=None):
        elapsed = max(0., ended - started)
        travel = distance(before, after) if before is not None and after is not None else None
        deceleration = None
        if (mode == "brake" and travel is not None and .003 <= travel <= .065 and .10 <= elapsed <= 1.8
                and start_rate is not None and end_rate is not None and start_rate > end_rate >= 0.):
            observed = (start_rate**2 - end_rate**2) / (2 * travel)
            if .025 <= observed <= .65:
                deceleration = observed
                self.brake_decelerations.append(observed)
        self.segments.append({"mode": mode, "seconds": round(elapsed, 3), "from": before, "to": after,
                              "distance": round(travel, 5) if travel is not None else None,
                              "start_speed_kmh": start_speed, "end_speed_kmh": end_speed,
                              "start_map_rate": start_rate, "end_map_rate": end_rate,
                              "map_deceleration": deceleration})

    def report(self) -> list[dict]:
        return self.segments


def road_action(sample, rate, turn, *, powered, cautious=False, fast_turn=False, open_road=False):
    """Keep ordinary road speed above crawl and slow sooner for a tight turn."""
    speed = sample.kmh
    hard_turn = abs(turn) >= 40.
    if (speed is not None and speed >= (32 if hard_turn else 48)
            or rate is not None and rate >= (.052 if hard_turn else .075)
            or fast_turn and hard_turn and sample.band == "20+"):
        return "brake"
    if speed is not None:
        cutoff = 12 if cautious else 20 if hard_turn else 26
        if open_road and not cautious and abs(turn) <= 25.:
            cutoff = 38
        return "power" if speed < cutoff else "coast"
    if rate is not None and rate >= (.018 if cautious else .033 if hard_turn else .039):
        return "coast"
    if sample.band == "unknown":
        return "power" if powered else "coast"
    return "coast" if sample.band == "20+" or cautious and sample.band == "10-19" else "power"
