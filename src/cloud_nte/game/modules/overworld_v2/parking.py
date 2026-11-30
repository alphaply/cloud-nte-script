"""Low-speed parking in the marked area inside the south gate."""

import math

from .routes import GATE, angle_diff_deg, distance
from .vehicle_control import _brake_to_rest, safe_abort, vehicle_map_fix

# Inner red border registered to police_camp_road_map.png. Aim at the road
# in the southeast portion of the box when approaching from the gate.
PARKING_BOUNDS = (.499, .530, .891, .931)
TARGET = (.521, .927)
RUNUP = (TARGET[0], GATE[1] + .054)
GATE_INSIDE_DEPTH = .018
RUNUP_BOUNDS = (.445, .597, GATE[1] + .015, GATE[1] + .16)
HEADING = 0.
HEADING_TOLERANCE = 2.
LANE_TOLERANCE = .004
POSITION_TOLERANCE = .004


def on_entry_line(point, heading):
    if abs(angle_diff_deg(heading, HEADING)) > HEADING_TOLERANCE:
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
    return in_parking_area(point) and distance(point, TARGET) <= POSITION_TOLERANCE and on_entry_line(point, heading)


def can_align_parking(point):
    return .435 <= point[0] <= .582 and .885 <= point[1] <= GATE[1] - GATE_INSIDE_DEPTH


def _runup_area(point):
    left, right, top, bottom = RUNUP_BOUNDS
    return left <= point[0] <= right and top <= point[1] <= bottom


def parking_move(point, heading, curvature, *, runup=False):
    """Compare short forward and reverse arcs, including a change of gear before arrival."""
    target = RUNUP if runup else TARGET
    inside = _runup_area if runup else can_align_parking
    arrived = aligned_runup if runup else parked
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


async def align_runup(game):
    return await _align(game, runup=True)


async def align_parking(game):
    return await _align(game, runup=False)


async def _align(game, *, runup):
    target = RUNUP if runup else TARGET
    arrived = aligned_runup if runup else parked
    inside = _runup_area if runup else can_align_parking
    label = "门外垂直对线" if runup else "红框定点停车"
    point, heading = await vehicle_map_fix(game)
    trace = []
    ctl = game.browser.input
    curvature = 900.
    gain = {"w": .023, "s": .023}
    for attempt in range(21):
        if arrived(point, heading):
            # A second map opening distinguishes a stable parked pose from a
            # one-frame arrow or map-registration shift at the edge of the box.
            point, heading = await vehicle_map_fix(game)
            if arrived(point, heading):
                return point, heading, trace
        if attempt == 20 or not inside(point):
            break
        move = parking_move(point, heading, curvature, runup=runup)
        if move is None:
            break
        step, turn = move
        gear = "w" if step > 0 else "s"
        side = {-1: "a", 0: None, 1: "d"}[turn]
        seconds = min(1.8, max(.30, (abs(step) / gain[gear]) ** .55))
        if side:
            await ctl.key_down(side)
        try:
            await ctl.hold(gear, seconds)
        finally:
            if side:
                await ctl.key_up(side)
        await _brake_to_rest(game, "Space")
        after, yaw = await vehicle_map_fix(game)
        travel = distance(point, after)
        trace.append(dict(start=point, heading=heading, gear=gear, steer=side, seconds=round(seconds, 2),
                          end=after, end_heading=yaw))
        game.ctx.log(f"{label} {len(trace)}：{gear.upper()}+{(side or '直行').upper()} {seconds:.2f} 秒，"
                     f"车位 {after[0]:.4f},{after[1]:.4f}，车头 {yaw:.1f}°，离目标 {distance(after, target):.4f}")
        gain[gear] = max(.007, min(.060, .5 * gain[gear] + .5 * travel / seconds**1.82))
        if side and travel > .004:
            observed = angle_diff_deg(yaw, heading) / (math.copysign(travel, step) * turn)
            if observed > 0:
                curvature = max(350., min(1800., .5 * curvature + .5 * observed))
        point, heading = after, yaw
    await safe_abort(game, "overworld_v2_gate_runup_offset" if runup else "overworld_v2_gate_parking_offset",
                     f"{label}未通过，保留现场",
                     position=point, state={"heading": heading, "target": target,
                                            "target_heading": HEADING, "moves": trace}, capture_map=True)
