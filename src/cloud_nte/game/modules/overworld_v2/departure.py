"""Select the launch manoeuvre and align the police car with the gate."""

from __future__ import annotations

import math
import time

from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER
from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld.overworld_patrol import arrow
from cloud_nte.runtime.browser import TaskError

from .routes import GATE, angle_diff_deg, bearing_deg, distance, path_progress, segment_progress
from .vehicle_control import _roadside_pose, pulse_throttle

GATE_HALF_WIDTH = .024


def _gate_intercept(point, heading):
    """Signed lateral miss where the chassis ray meets the south wall."""
    north = math.cos(math.radians(heading))
    ahead = point[1] - GATE[1]
    if ahead < 0 or north <= .05:
        return None
    return point[0] - GATE[0] + ahead * math.sin(math.radians(heading)) / north


def direct_gate_target(point):
    """Aim for the gate axis with space to straighten, then advance through the opening."""
    aim_y = max(GATE[1], min(GATE[1] + .075, point[1] - .065))
    return GATE[0], aim_y


# North-up positions. The tower and tree centers are the stopped collision car poses;
# keep a margin around each for the obstacle footprint, vehicle width and map error.
TOWER_STOP = (.524, 1.404)
TREE_STOP = (.4925, 1.2264)
APPROACH_POINTS = ((.288, 1.590), (.288, 1.497), (.348, 1.400), (.443, 1.345),
                   (.539, 1.290), (.553, 1.208), (.520, 1.115), (.5195, 1.075),
                   (.5195, GATE[1]))
CLEARANCES = ((TOWER_STOP, .055, -1), (TREE_STOP, .045, 1))


def approach_target(point):
    """Look ahead along the surveyed corridor and keep turns clear of known contacts."""
    progress = path_progress(point, APPROACH_POINTS)
    index = progress["segment_index"]
    begin = segment_progress(point, APPROACH_POINTS[index], APPROACH_POINTS[index + 1])["closest"]
    lead = .055
    target = APPROACH_POINTS[-1]
    for end in APPROACH_POINTS[index + 1:]:
        length = distance(begin, end)
        if length > lead:
            target = tuple(a + (b - a) * lead / length for a, b in zip(begin, end))
            break
        lead -= length
        begin = end
    for obstacle, radius, side in CLEARANCES:
        if point[1] > obstacle[1] - radius and segment_progress(obstacle, point, target)["deviation"] < radius:
            target = (obstacle[0] + side * (radius + .015), max(obstacle[1], point[1] - .035))
    return target


def westbound_pickup(point, heading):
    return (.235 <= point[0] <= .325 and 1.535 <= point[1] <= 1.64
            and abs(angle_diff_deg(265., heading)) <= 25.)


def departure_mode(point, heading):
    if point[1] <= GATE[1] + .16:
        return "gate"
    if westbound_pickup(point, heading):
        return "reverse_to_opening"
    return "different_spawn"


def forward_steering(error_degrees):
    """North-up clockwise bearings: positive error turns right in forward gear."""
    magnitude = abs(error_degrees)
    if magnitude < 3:
        return None, 0.
    return ("d" if error_degrees > 0 else "a"), min(.65, max(.08, magnitude / 90))


async def start_toward_camp(game, pixels, *, initial_pose=None):
    """Back into turning room, then steer toward the measured guardrail opening."""
    pose = initial_pose or _roadside_pose(pixels)
    game.police_pickup_position = pose[0] if pose else None
    if pose is None:
        return None
    point, heading = pose
    mode = departure_mode(point, heading)
    if mode == "gate":
        return None
    if mode == "different_spawn":
        raise TaskError("overworld_v2_reference_spawn", "警车未在示范路肩上，保存起点并消星",
                        details={"position": point, "heading": heading})
    ctl = game.browser.input
    game.gate_alignment_started = game.police_first_gas_at = time.monotonic()
    game.last_parked_world_map = None
    reverse = min(2.05, max(1.25, angle_diff_deg(317., heading) / 30.))
    game.ctx.log(f"公路起步 S+A 倒出转向空间 {reverse:.2f} 秒")
    await ctl.key_down("s")
    try:
        await ctl.hold("a", reverse)
    finally:
        await ctl.key_up("s")
    live = reference(await game.frame(fresh=True))
    yaw = arrow(live, MINIMAP_ARROW_CENTER)
    target = APPROACH_POINTS[1]
    # On a missing arrow use the demonstrated forward-right pulse, then
    # acquire a fresh pose before the corridor controller makes another turn.
    error = angle_diff_deg(bearing_deg(point, target), math.degrees(yaw)) if yaw is not None else 42.
    steer = "d" if error > 3. else "a" if error < -3. else None
    await pulse_throttle(game, 1.9, 0., steer_key=steer, steer_seconds=min(1.46, abs(error) / 33.))
    return {"point": point, "heading": heading, "target": target, "reverse_seconds": reverse,
            "post_reverse_heading": math.degrees(yaw) % 360 if yaw is not None else None}
