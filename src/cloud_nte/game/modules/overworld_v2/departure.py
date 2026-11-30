"""Select the launch manoeuvre and align the police car with the gate."""

from __future__ import annotations

import asyncio
import math
import time

import cv2

from cloud_nte.game.modules.overworld.overworld_navigation import reference

from .routes import GATE, SOUTH_APPROACH, angle_diff_deg, bearing_deg
from .vehicle_control import _brake_to_rest, _roadside_pose, pulse_throttle
from .vision import cruiser_speed_band, vehicle_minimap_step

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
    lateral = point[0] - GATE[0]
    gap = point[1] - GATE[1]
    if -.014 <= gap < .055 and abs(lateral) >= GATE_HALF_WIDTH:
        return "wall"
    turn = angle_diff_deg(bearing_deg(point, access_road_target(point)), heading)
    if gap < .12 and abs(turn) <= GATE_ALIGN_DEGREES:
        return "direct"
    return "reverse" if abs(turn) >= 65 else "rolling"


def boarding_departure(pixels):
    pose = _roadside_pose(pixels)
    if pose is None:
        return "locate"
    return departure_mode(*pose)


async def reverse_and_stop(game, pixels, *, initial_pose=None):
    """Turn on the rolling reverse gear briefly, then get a new stationary map fix."""
    ctl = game.browser.input
    pose = initial_pose or _roadside_pose(pixels)
    current_heading = pose[1] if pose is not None else None
    initial_heading = current_heading
    travel = 0.
    side = None
    first_motion = None
    previous_mini = cv2.cvtColor(pixels[50:226,68:244], cv2.COLOR_BGR2GRAY)

    async def steer_reverse():
        nonlocal side
        if pose is None:
            return
        error = angle_diff_deg(bearing_deg(pose[0], access_road_target(pose[0])), pose[1])
        desired = ("a" if error > 0 else "d") if abs(error) > 8 else None
        if desired != side:
            if side:
                await ctl.key_up(side)
            side = desired
            if side:
                await ctl.key_down(side)

    await steer_reverse()
    started = time.monotonic()
    if getattr(game, "police_first_gas_at", None) is None:
        game.police_first_gas_at = started
    # Leave time to send the key-up before the 1.2 s input budget expires.
    release_deadline = asyncio.get_running_loop().time() + 1.15
    await ctl.key_down("s")
    try:
        async with asyncio.timeout_at(release_deadline):
            for _ in range(6):
                await asyncio.sleep(.17)
                pixels = reference(await game.frame(fresh=True))
                pose = _roadside_pose(pixels)
                if pose:
                    current_heading = pose[1]
                mini = cv2.cvtColor(pixels[50:226,68:244], cv2.COLOR_BGR2GRAY)
                movement = vehicle_minimap_step(previous_mini, mini)
                previous_mini = mini
                if movement is not None and current_heading is not None and math.hypot(*movement) <= .025:
                    # A camera zoom as the driver HUD appears can shift the
                    # roadside fix. Count only local motion along the rear axle.
                    yaw = math.radians(current_heading)
                    dx, dy = map(float, movement)
                    travel += max(0., -dx * math.sin(yaw) + dy * math.cos(yaw))
                speed = cruiser_speed_band(pixels)
                if first_motion is None and (travel >= .003 or speed in ("1-9", "10-19", "20+")):
                    first_motion = time.monotonic()
                if travel >= .03 or speed in ("10-19", "20+"):
                    break
                if pose and abs(angle_diff_deg(bearing_deg(pose[0], access_road_target(pose[0])), pose[1])) <= 20:
                    break
                await steer_reverse()
    except TimeoutError:
        pass
    finally:
        await ctl.key_up("s")
        held = time.monotonic() - started
        if side:
            await ctl.key_up(side)
    stopped = await _brake_to_rest(game, "Space")
    game.ctx.log(f"取车短倒按 S {held:.2f} 秒，后移约 {travel:.3f}，停车后重新定位")
    return stopped, {"initial_heading": initial_heading, "final_heading": current_heading,
                     "reverse_steer": side, "held_seconds": round(held, 3), "distance": round(travel, 4),
                     "seconds": round(time.monotonic() - started, 3), "first_motion_at": first_motion}


def forward_steering(error_degrees):
    """North-up clockwise bearings: positive error turns right in forward gear."""
    magnitude = abs(error_degrees)
    if magnitude < 3:
        return None, 0.
    return ("d" if error_degrees > 0 else "a"), min(.65, max(.08, magnitude / 90))


async def start_toward_camp(game, pixels, *, initial_pose=None):
    """Begin low-speed alignment immediately after reversing."""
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
