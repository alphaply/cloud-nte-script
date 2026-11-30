"""Low-speed parking in the marked area inside the south gate."""

import asyncio
import math
import time

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.game.modules.overworld.overworld_patrol import arrow

from .routes import GATE, angle_diff_deg, distance
from .vehicle_control import (
    _brake_to_rest,
    _checkpoint_motion,
    _driving_minimap,
    safe_abort,
    vehicle_map_fix,
)
from .vision import (
    SOUTH_GATE_LANDMARK,
    south_gate_landmark_position,
    south_gate_marker_below_arrow,
    stopped_police_meter,
)

# Inner red border registered to police_camp_road_map.png. Aim at the road
# in the southeast portion of the box when approaching from the gate.
PARKING_BOUNDS = (.499, .530, .891, .931)
TARGET = (.521, .927)
RUNUP = (TARGET[0], GATE[1] + .054)
GATE_INSIDE_DEPTH = .018
RUNUP_BOUNDS = (.445, .597, GATE[1] + .015, GATE[1] + .16)
HEADING = 0.
HEADING_TOLERANCE = 5.
RUNUP_HEADING_TOLERANCE = 2.
# The stationary minimap arrow can differ from the final world map by several degrees.
PARKING_ESTIMATE_HEADING_TOLERANCE = 8.
LANE_TOLERANCE = .004


def on_entry_line(point, heading):
    if abs(angle_diff_deg(heading, HEADING)) > RUNUP_HEADING_TOLERANCE:
        return False
    # A small yaw error outside the gate can miss the final point over the full run.
    projected_x = point[0] + (point[1] - TARGET[1]) * math.tan(math.radians(heading))
    return abs(point[0] - TARGET[0]) <= LANE_TOLERANCE and abs(projected_x - TARGET[0]) <= LANE_TOLERANCE


def aligned_runup(point, heading):
    return abs(point[1] - RUNUP[1]) <= .009 and on_entry_line(point, heading)


def in_parking_area(point):
    left, right, top, bottom = PARKING_BOUNDS
    return left <= point[0] <= right and top <= point[1] <= bottom


def parked(point, heading):
    return in_parking_area(point) and abs(angle_diff_deg(heading, HEADING)) <= HEADING_TOLERANCE


def _parking_estimate_ready(point, heading):
    return in_parking_area(point) and abs(angle_diff_deg(heading, HEADING)) <= PARKING_ESTIMATE_HEADING_TOLERANCE


def can_align_parking(point):
    return .435 <= point[0] <= .582 and .885 <= point[1] <= GATE[1] - GATE_INSIDE_DEPTH


def _runup_area(point):
    left, right, top, bottom = RUNUP_BOUNDS
    return left <= point[0] <= right and top <= point[1] <= bottom


def parking_move(point, heading, curvature, *, runup=False, correcting=False):
    """Compare short forward and reverse arcs, including a change of gear before arrival."""
    target = RUNUP if runup else TARGET
    inside = _runup_area if runup else can_align_parking
    arrived = aligned_runup if runup else (parked if correcting else _parking_estimate_ready)
    if arrived(point, heading):
        return None
    if on_entry_line(point, heading) and abs(point[1] - target[1]) > .002:
        return max(-.033, min(.033, point[1] - target[1])), 0

    def cost(x, y, yaw):
        return distance((x, y), target) + abs(angle_diff_deg(yaw, HEADING)) * .00065

    frontier = [(0., 0., *point, heading, None)]
    best = (float("inf"), None)
    for _ in range(6):
        next_moves = {}
        arrivals = []
        for _, travelled, x, y, yaw, first in frontier:
            for step in (.002, -.002, .004, -.004, .009, -.009, .018, -.018, .033, -.033):
                for turn in (-1, 0, 1):
                    delta = turn * curvature * step
                    mid = math.radians(yaw + delta / 2)
                    nx, ny = x + step * math.sin(mid), y - step * math.cos(mid)
                    if not inside((nx, ny)):
                        continue
                    nyaw = (yaw + delta) % 360.
                    path_cost = travelled + abs(step) * .09 + .0007
                    score = cost(nx, ny, nyaw) + path_cost
                    action = first or (step, turn)
                    if arrived((nx, ny), nyaw):
                        arrivals.append((score, action))
                    if score < best[0]:
                        best = score, action
                    cell = round(nx / .002), round(ny / .002), round(nyaw / 3.)
                    if cell not in next_moves or next_moves[cell][0] > score:
                        next_moves[cell] = (score, path_cost, nx, ny, nyaw, action)
        if arrivals:
            return min(arrivals, key=lambda item: item[0])[1]
        frontier = sorted(next_moves.values(), key=lambda item: item[0])[:160]
    return frontier[0][-1] if frontier else best[1]


def _parking_minimap(pixels):
    bearing = arrow(pixels, (156, 138), refine_north=True)
    if bearing is None:
        return None
    gate_position = south_gate_landmark_position(pixels)
    landmark = None
    if gate_position is not None:
        landmark = SOUTH_GATE_LANDMARK, gate_position
    else:
        partial_gate = south_gate_marker_below_arrow(pixels)
        if partial_gate is not None:
            landmark = "gate_below_arrow", partial_gate
    return _driving_minimap(pixels), math.degrees(bearing), landmark


async def _parked_minimap(game, pixels=None):
    for attempt in range(4):
        if attempt or pixels is None:
            pixels = reference(await game.frame(fresh=True))
        if stopped_police_meter(pixels):
            result = _parking_minimap(pixels)
            if result is not None:
                return result
        await asyncio.sleep(.12)
    return None


def _parking_heading(bearing, bias, *, correcting=False):
    if correcting:
        return (bearing + bias) % 360.
    error = abs(angle_diff_deg(bearing, HEADING))
    # The gate-entry arrow offset was observed on a different orientation.
    # Smoothly hand over to the direct north-up reading around the target yaw.
    weight = min(1., max(0., (error - 12.) / 12.))
    return (bearing + bias * weight) % 360.


def _full_gate_position(landmark, offset=(0., 0.)):
    if landmark is not None and landmark[0] == SOUTH_GATE_LANDMARK and offset is not None:
        return tuple(value + delta for value, delta in zip(landmark[1], offset))
    return None


def _parking_pose_from_minimap(before, after, point, heading, bias, step, *,
                               correcting=False, position_offset=(0., 0.)):
    """Measure short parked-to-parked motion against the last accepted frame."""
    if after is None:
        return None
    before_mini, _, old_landmark = before
    after_mini, bearing, new_landmark = after
    same_landmark = old_landmark is not None and new_landmark is not None and old_landmark[0] == new_landmark[0]
    mark_motion = None
    if same_landmark:
        mark_motion = tuple(a - b for a, b in zip(new_landmark[1], old_landmark[1]))
    estimate = _full_gate_position(new_landmark, position_offset)
    if estimate is not None:
        if distance(estimate, point) > .060:
            return None
        movement = mark_motion if mark_motion is not None else tuple(a - b for a, b in zip(estimate, point))
        if math.hypot(*movement) > .045:
            return None
    else:
        movement = _checkpoint_motion(before_mini, after_mini)
        if mark_motion is not None:
            if movement is None and math.hypot(*mark_motion) <= .045:
                movement = mark_motion
            elif movement is not None and distance(movement, mark_motion) > .013:
                return None
        if movement is None:
            return None
        estimate = tuple(float(a + b) for a, b in zip(point, movement))
    yaw = _parking_heading(bearing, bias, correcting=correcting)
    delta = angle_diff_deg(yaw, heading)
    dx, dy = movement
    midpoint = math.radians(heading + delta / 2)
    along = dx * math.sin(midpoint) - dy * math.cos(midpoint)
    if abs(delta) > 80. or math.copysign(1., step) * along < -.004:
        return None
    return (estimate, yaw) if can_align_parking(estimate) else None


async def align_parking(game, *, tracked_pose):
    """Continue the gate minimap track and open the map only for the final parked pose."""
    point, heading = tracked_pose
    trace = []
    ctl = game.browser.input
    curvature = 900.
    gain = {"w": .023, "s": .023}
    minimum_hold = {"w": .30, "s": .30}
    minimap = None
    bias = getattr(game, "gate_heading_bias", 0.)
    position_offset = (0., 0.)
    correction_anchor = None
    correction_moves = 0
    start_estimate = None
    first_map_evidence = None
    map_evidence = None
    failure = "红框定点停车未通过，保留现场"
    while True:
        correcting = correction_anchor is not None
        ready = parked if correcting else _parking_estimate_ready
        if ready(point, heading):
            minimap = await _parked_minimap(game)
            if minimap is None:
                failure = "最终开图前未确认车辆零速和车头，已保留停车现场"
                break
            heading = _parking_heading(minimap[1], bias, correcting=correcting)
            measured = _full_gate_position(minimap[2], position_offset)
            if measured is not None:
                point = measured
        if ready(point, heading):
            if correction_anchor is not None:
                start_point, start_heading = correction_anchor
                changed = distance(start_point, point) >= .001 or abs(angle_diff_deg(heading, start_heading)) >= 1.
                if not correction_moves or not changed:
                    failure = "停车修正后未确认有效位移或转向，已保留停车现场"
                    break
            start_estimate = point, heading
            game.gate_map_phase = "final_verify" if correcting else "final"
            try:
                point, heading = await vehicle_map_fix(game)
            finally:
                game.gate_map_phase = "driving"
            if parked(point, heading):
                return point, heading, trace
            parked_map = getattr(game, "last_parked_world_map", None)
            if parked_map is not None and parked_map[1] == point:
                map_evidence = await game.capture_evidence(f"police_gate_parking_map_{time.time_ns()}",
                                                           frame=parked_map[2], required=True)
            failure = "终点地图未确认红框车位和朝向，已停车保留现场"
            if correcting or not can_align_parking(point):
                break
            first_map_evidence = map_evidence
            correction_anchor = point, heading
            minimap = await _parked_minimap(game)
            if minimap is None:
                failure = "终点地图超限，关图后未确认车辆零速和车头，已保留停车现场"
                break
            bias = angle_diff_deg(heading, minimap[1])
            measured = _full_gate_position(minimap[2])
            position_offset = tuple(a - b for a, b in zip(point, measured)) if measured is not None else None
            game.ctx.log(f"终点地图校准车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°，进行一次停车修正")
            continue
        moves_exhausted = correction_moves >= 4 if correcting else len(trace) >= 20
        if moves_exhausted or not can_align_parking(point):
            break
        if minimap is None:
            minimap = await _parked_minimap(game)
            if minimap is None:
                failure = "车已停稳，小地图无法确认初始车头和车位"
                break
            heading = _parking_heading(minimap[1], bias, correcting=correcting)
            landmark = minimap[2]
            if landmark is not None and landmark[0] == SOUTH_GATE_LANDMARK:
                point = landmark[1]
                if not can_align_parking(point):
                    failure = "车已停稳，南门图标确认车位已离开停车区域"
                    break
            if ready(point, heading):
                    continue
        move = parking_move(point, heading, curvature, correcting=correcting)
        if move is None:
            break
        step, turn = move
        gear = "w" if step > 0 else "s"
        side = {-1: "a", 0: None, 1: "d"}[turn]
        seconds = min(1.8, max(minimum_hold[gear], (abs(step) / gain[gear]) ** .55))
        game.last_parked_world_map = None
        if side:
            await ctl.key_down(side)
        try:
            await ctl.hold(gear, seconds)
        finally:
            if side:
                await ctl.key_up(side)
        stopped = await _brake_to_rest(game, "Space")
        current = await _parked_minimap(game, stopped)
        fix = _parking_pose_from_minimap(minimap, current, point, heading, bias, step,
                                        correcting=correcting, position_offset=position_offset)
        movement = dict(start=point, heading=heading, gear=gear, steer=side, seconds=round(seconds, 2))
        if correcting:
            correction_moves += 1
            movement["after_map_correction"] = True
        for _ in range(2):
            if fix is not None or current is None:
                break
            current = await _parked_minimap(game)
            fix = _parking_pose_from_minimap(minimap, current, point, heading, bias, step,
                                            correcting=correcting, position_offset=position_offset)
        if fix is None:
            trace.append({**movement, "end": None, "end_heading": None, "position_source": "unconfirmed"})
            failure = "红框停车小地图定位丢失，已停车保留现场"
            break
        after, yaw = fix
        minimap = current
        travel = distance(point, after)
        landmark = current[2]
        source = "south_gate_landmark" if _full_gate_position(landmark, position_offset) is not None else "minimap"
        trace.append({**movement, "end": after, "end_heading": yaw, "position_source": source})
        game.ctx.log(f"红框定点停车 {len(trace)}：{gear.upper()}+{(side or '直行').upper()} {seconds:.2f} 秒，"
                     f"车位 {after[0]:.4f},{after[1]:.4f}，车头 {yaw:.1f}°，离目标 {distance(after, TARGET):.4f}")
        gain[gear] = max(.007, min(.060, .5 * gain[gear] + .5 * travel / seconds**1.82))
        if travel < .001:
            minimum_hold[gear] = min(1.35, seconds + .20)
        else:
            minimum_hold[gear] = max(.30, minimum_hold[gear] - .10)
        if side and travel > .004:
            observed = angle_diff_deg(yaw, heading) / (math.copysign(travel, step) * turn)
            if observed > 0:
                curvature = max(350., min(1800., .5 * curvature + .5 * observed))
        point, heading = after, yaw
    await safe_abort(game, "overworld_v2_gate_parking_offset", failure,
                     position=point, state={"heading": heading, "target": TARGET, "target_heading": HEADING,
                                            "moves": trace, "estimated_parking_pose": start_estimate,
                                            "first_map_evidence": first_map_evidence, "map_evidence": map_evidence})
