"""Select the launch manoeuvre and align the police car with the gate."""

from __future__ import annotations

import asyncio
import math
import time

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from .routes import GATE, SOUTH_APPROACH, angle_diff_deg, bearing_deg, distance
from .vehicle_control import _brake_to_rest, _roadside_pose, pulse_throttle
from .vision import cruiser_speed_band

GATE_SLOPE_DISTANCE = .15
GATE_ALIGN_DEGREES = 7.
GATE_HALF_WIDTH = .024


def _gate_intercept(point, heading):
    """Signed lateral miss where the chassis ray meets the south wall."""
    north = math.cos(math.radians(heading))
    ahead = point[1] - GATE[1]
    if ahead < 0 or north <= .05:
        return None
    return point[0] - GATE[0] + ahead * math.sin(math.radians(heading)) / north


def departure_mode(point, heading):
    lateral = point[0] - GATE[0]
    gap = point[1] - GATE[1]
    if -.014 <= gap < .055 and abs(lateral) >= GATE_HALF_WIDTH:
        return "wall"
    intercept = _gate_intercept(point, heading)
    if intercept is not None and abs(intercept) < GATE_HALF_WIDTH:
        return "direct"
    turn = angle_diff_deg(bearing_deg(point, GATE), heading)
    return "reverse" if abs(turn) >= 65 else "rolling"


def boarding_departure(pixels):
    pose = _roadside_pose(pixels)
    if pose is None:
        return "locate"
    return departure_mode(*pose)


async def reverse_and_stop(game, pixels, *, initial_pose=None):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    ctl = game.browser.input
    pose = initial_pose or _roadside_pose(pixels)
    if pose:
        point, heading = pose
    else:
        bearing = arrow(pixels, (156, 138))
        heading = math.degrees(bearing) % 360 if bearing is not None else None
        point = SOUTH_APPROACH[0]
    game.ctx.log(f"倒车拉开距离，初始箭头 {heading}°，按门洞方位摆正车头")
    started = time.monotonic()
    first_motion = None
    current_heading, side, turn_time = heading, None, 0.
    origin = point
    rolling = turning = False
    still = 0
    previous_fix = None
    exit_reason = "倒车窗口结束"
    for _ in range(16):
        elapsed = time.monotonic() - started
        if elapsed >= 10:
            break
        speed = cruiser_speed_band(pixels)
        turning |= (distance(point, origin) >= .050 or elapsed >= 2.0
                    or distance(point, (.573, 1.520)) <= .08)
        desired = bearing_deg(point, GATE)
        delta = angle_diff_deg(desired, current_heading) if turning and current_heading is not None else 0.
        if turning and pose and (abs(delta) <= 20 or departure_mode(point, current_heading) == "direct"):
            exit_reason = "已有向前微调空间" if abs(delta) > GATE_ALIGN_DEGREES else "倒车已取得进场方向"
            break
        steer = ("a" if delta > 0 else "d") if abs(delta) > 4 else None
        tap = min(.40, max(.07, abs(delta)/100))
        # Coast at the upper speed band, still steering on rolling wheels.
        gas = speed != "20+"
        if gas:
            if getattr(game, "police_first_gas_at", None) is None:
                game.police_first_gas_at = time.monotonic()
            await ctl.key_down("s")
        try:
            if steer:
                await ctl.hold(steer, tap)
                turn_time += tap
                side = steer
            if turning and abs(delta) > 40 and steer:
                await asyncio.sleep(.06)
                await ctl.hold(steer, tap)
                turn_time += tap
            else:
                await asyncio.sleep(.46 - (tap if steer else 0.))
        finally:
            if gas:
                await ctl.key_up("s")
        pixels = reference(await game.frame(fresh=True))
        pose = _roadside_pose(pixels)
        speed = cruiser_speed_band(pixels)
        rolling |= speed in ("1-9", "10-19", "20+")
        if rolling and first_motion is None:
            first_motion = time.monotonic()
        if pose:
            point, current_heading = pose
        else:
            chassis = arrow(pixels, (156, 138))
            current_heading = math.degrees(chassis) % 360 if chassis is not None else None
        stalled = (pose and previous_fix and distance(point, previous_fix) < .003
                   and speed in ("unknown", "zero"))
        still = still + 1 if stalled else 0
        previous_fix = point if pose else None
        if rolling and (speed == "zero" or still >= 2):
            exit_reason = "倒车曾有速度，现已停住，松 S 驶离"
            break
    stopped = await _brake_to_rest(game, "ShiftLeft")
    game.ctx.log(f"{exit_reason}，末次车头 {current_heading}°，切前进挡点油")
    return stopped, {"initial_heading": heading, "final_heading": current_heading,
                     "reverse_steer": side, "steer_seconds": turn_time, "reason": exit_reason,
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
    if not (-.35 <= point[0] <= 1.2 and .65 <= point[1] <= 2.1) or distance(point, GATE) <= .037:
        return None
    target = GATE
    delta = 0. if departure_mode(point, heading) == "direct" else angle_diff_deg(bearing_deg(point, target), heading)
    side, duration = forward_steering(delta)
    await pulse_throttle(game, .80, 0, steer_key=side, steer_seconds=duration)
    return {"point": point, "heading": heading, "target": target, "turn": delta}
