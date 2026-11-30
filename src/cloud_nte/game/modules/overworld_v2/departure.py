"""Select the launch manoeuvre and align the police car with the gate."""

from __future__ import annotations

import math
import time

from .routes import GATE, SOUTH_APPROACH, angle_diff_deg, bearing_deg
from .vehicle_control import _roadside_pose, pulse_throttle

GATE_ALIGN_DEGREES = 7.
GATE_HALF_WIDTH = .024


def _gate_intercept(point, heading):
    """Signed lateral miss where the chassis ray meets the south wall."""
    north = math.cos(math.radians(heading))
    ahead = point[1] - GATE[1]
    if ahead < 0 or north <= .05:
        return None
    return point[0] - GATE[0] + ahead * math.sin(math.radians(heading)) / north


def access_road_target(point, *, fast=False):
    """Follow the surveyed dirt road, using its southern junction as the entry."""
    if beside_roadside_tents(point):
        # The tents stand north of the paved road, west of the dirt turn.
        # Head back toward pavement before trying to climb the dirt approach.
        return (.280, max(1.548, min(1.59, point[1] + .012)))
    y = point[1] - (.080 if fast else .055)
    if point[1] > SOUTH_APPROACH[0][1] + .025:
        return SOUTH_APPROACH[0]
    for a, b in zip(SOUTH_APPROACH, SOUTH_APPROACH[1:]):
        if b[1] < y <= a[1]:
            t = (y - a[1]) / (b[1] - a[1])
            return (a[0] + t * (b[0] - a[0]), y)
    return GATE


def beside_roadside_tents(point):
    return point[0] < .254 and 1.43 < point[1] < 1.62


def needs_southern_turn(point, heading):
    """Keep a west-facing start near the flag away from the campsite north of the road."""
    return .17 <= point[0] <= .36 and 1.52 <= point[1] <= 1.68 and -130. <= angle_diff_deg(heading, 0.) <= -55.


def departure_mode(point, heading):
    """Leave tight entrance positions to the gate controller."""
    lateral = point[0] - GATE[0]
    gap = point[1] - GATE[1]
    if -.014 <= gap < .055 and abs(lateral) >= GATE_HALF_WIDTH:
        return "wall"
    turn = angle_diff_deg(bearing_deg(point, access_road_target(point)), heading)
    if gap < .12 and abs(turn) <= GATE_ALIGN_DEGREES:
        return "direct"
    return "rolling"


def forward_steering(error_degrees):
    """North-up clockwise bearings: positive error turns right in forward gear."""
    magnitude = abs(error_degrees)
    if magnitude < 3:
        return None, 0.
    return ("d" if error_degrees > 0 else "a"), min(.65, max(.08, magnitude / 90))


async def start_toward_camp(game, pixels, *, initial_pose=None):
    """Start on the road with a low-speed forward steering pulse."""
    game.gate_alignment_started = time.monotonic()
    pose = initial_pose or _roadside_pose(pixels)
    if pose is None:
        return None
    point, heading = pose
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1) or point[1] - GATE[1] <= .075:
        return None
    target = access_road_target(point)
    game.gate_departure_turn_south = needs_southern_turn(point, heading)
    delta = -90. if game.gate_departure_turn_south else angle_diff_deg(bearing_deg(point, target), heading)
    side, duration = forward_steering(delta)
    await pulse_throttle(game, .80, 0, steer_key=side, steer_seconds=duration)
    return {"point": point, "heading": heading, "target": target, "turn": delta}
