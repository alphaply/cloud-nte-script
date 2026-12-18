"""Walk the training ground's road network, confirming position at patrol stops."""

import asyncio
import heapq
import math
from functools import lru_cache
from itertools import permutations

import cv2
import numpy as np

from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER
from cloud_nte.game.modules.overworld.overworld_field import (
    climbing,
    cone_bearing,
    cone_ring,
    controls,
    field_hud,
    minimap,
    release_wall,
    vault_fence,
)
from cloud_nte.game.modules.overworld.overworld_landmarks import (
    CENTRAL_EAST,
    GATE,
    NE_BRIDGE,
    SECTORS,
    atlas,
)
from cloud_nte.game.modules.overworld.overworld_minimap import minimap_position
from cloud_nte.game.modules.overworld.overworld_navigation import locate, open_map, reference
from cloud_nte.runtime.browser import TaskError

# The road from the west landing curves south of the fenced yard before
# turning west. Joining the endpoints by a straight line runs into the mesh.
BANK_STREET = ((422,307),(439,315),(454,321),(469,322),(486,318),(500,309),(510,300))
FENCE_BENDS = {atlas(439,315), atlas(469,322), atlas(500,309)}
ROAD_LINES = (
    ((362,647),(354,619),(343,608),(319,600),(315,583),(314,550)),
    ((314,550),(325,535),(346,524),(367,510),(387,498),(423,493),(445,483),
     (470,479),(510,479),(548,479)),
    ((325,535),(325,496),(324,462),(320,452)),
    ((548,479),(566,474),(581,463),(587,441),(598,416),(608,399),(600,389),
     (578,388),(568,374),(569,357),(583,343),(602,334),(606,318),(600,298),
     (589,282),(565,225),(550,185),(533,147)),
    ((320,452),(310,432),(290,414),(269,409),(245,411),(228,418),(211,432)),
    ((211,432),(207,414),(203,385),(207,356),(211,319),(220,287),(225,251),
     (245,230),(264,220),(276,197),(281,177),(281,161),(297,149),(309,124),
     (316,98),(302,96)),
    ((302,96),(277,97),(252,101),(231,112),(209,115),(180,117),(161,123),
     (149,133),(116,132),(109,151),(107,181),(92,200),(83,221),(83,245),
     (90,270),(110,297),(94,306),(82,322),(76,353),(75,369),(84,382),
     (78,397),(75,415),(80,433)),
    ((80,433),(99,432),(120,438),(120,487),(125,526),(129,551),(143,562),
     (163,567),(180,568),(197,539),(216,513),(230,497),(255,510),(281,521),
     (302,539),(314,550)),
    ((120,438),(142,420),(160,405),(180,416),(211,432),(222,455),(230,497)),
    # The inner block has fenced storage bays. Follow the street outside each
    # frontage, including the bend between the south and east streets.
    ((320,452),(338,444),(359,439),(379,436),(398,432),(408,423),(415,407),
     (418,385),(421,361),(421,336),(421,315),(422,307),(403,302),(378,298),
     (354,293),(328,288),(310,282),(300,277),(294,291),(288,309),(285,328),
     (287,350),(291,371),(289,390),(285,411),(290,414),(305,425),(320,452)),
    ((300,277),(291,261),(283,241),(275,219),(264,220)),
    ((264,220),(286,213),(315,210),(333,204),(349,191),(364,179),
     (369,163),(389,148),(402,135),(408,121),(402,108),(387,99),(371,95),(348,95),(316,98)),
    ((421,315), *BANK_STREET),
)
ROAD_GRAPH = {}
EDGES = []
for line in ROAD_LINES:
    points = [atlas(*p) for p in line]
    for a, b in zip(points, points[1:]):
        ROAD_GRAPH.setdefault(a, []).append(b)
        ROAD_GRAPH.setdefault(b, []).append(a)
        EDGES.append((a, b))
BRIDGE_ENDS = {atlas(x,y) for x,y in ((470,479),(548,479),(589,282),(565,225))}
# The fenced street stops at the west landing. The river is outside the walkable road graph.
WEST_BANK = atlas(510,300)


# Map footprints enlarged by a small walking clearance. The south rectangle
# includes the line of crates the character can get stuck behind after a skill.
BUILDINGS = ((324,399,369,426),(253,424,300,466),(312,315,353,337),(312,332,335,355),
             (359,315,394,341),(375,353,402,389),(427,326,451,359),
             (427,381,451,432),(252,323,279,394),(348,259,380,285))


def map_pixel(point):
    return round(41 + point[0]*618), round(38 + point[1]*618)


def clear_of_buildings(start, end):
    a, b = map_pixel(start), map_pixel(end)
    return not any(cv2.clipLine((x,y,r-x+1,t-y+1), a, b)[0] for x,y,r,t in BUILDINGS)


def road_entry(point):
    x,y = map_pixel(point)
    exits = [point]
    for left, top, right, bottom in BUILDINGS:
        if left <= x <= right and top <= y <= bottom:
            exits = [atlas(x,bottom+6), atlas(left-6,y), atlas(right+6,y), atlas(x,top-6)]
            break
    options = []
    for outside in exits:
        for edge in EDGES:
            a,b = edge
            dx,dy = b[0]-a[0], b[1]-a[1]
            t = np.clip(((outside[0]-a[0])*dx + (outside[1]-a[1])*dy)/(dx*dx+dy*dy), 0, 1)
            projected = (a[0]+dx*t, a[1]+dy*t)
            if clear_of_buildings(outside, projected):
                path = ([outside] if outside != point else []) + [projected]
                options.append((math.dist(point,outside)+math.dist(outside,projected), path, edge))
    if not options:
        raise TaskError("overworld_off_route", "建筑遮挡了接回道路的走法", details={"point": list(point)})
    _, path, edge = min(options, key=lambda item: item[0])
    return path, edge


def nearest_road(point):
    path, edge = road_entry(point)
    return path[-1], edge


def road_route(start, goal):
    """Rejoin the closest road at its projection, then follow connected edges."""
    entry, edge = road_entry(start)
    join = entry[-1]
    if math.dist(start, join) > .16:
        raise TaskError("overworld_off_route", "当前位置离已识别道路较远", details={"point": list(start)})
    queue = [(math.dist(join, v), v, [*entry, v]) for v in edge]
    heapq.heapify(queue)
    visited = set()
    while queue:
        cost, v, route = heapq.heappop(queue)
        if v in visited:
            continue
        if v == goal:
            return route
        visited.add(v)
        for w in ROAD_GRAPH[v]:
            if w not in visited:
                heapq.heappush(queue, (cost + math.dist(v, w), w, [*route, w]))
    raise ValueError("演训场点位未连通")


def next_leg(start, destination):
    points = []
    distance = 0
    previous = start
    for point in road_route(start, destination):
        length = math.dist(previous, point)
        if length < .011:
            continue
        distance += length
        points.append(point)
        previous = point
        if (distance >= .16 or (distance > .04 and point in BRIDGE_ENDS)
                or (distance > .032 and point in FENCE_BENDS)):
            break
    return points or [destination]


@lru_cache(maxsize=512)
def walking_distance(start, end):
    path = [start, *road_route(start, end)]
    return sum(math.dist(a,b) for a,b in zip(path,path[1:]))


def next_stop(start, visited, rates, *, west_first=True):
    """Cover every outstanding area; compare at most four stops within a sector."""
    sectors = (SECTORS[0], *reversed(SECTORS[1:])) if west_first else SECTORS
    remaining = [[s for s in sector if s.name not in visited] for sector in sectors]
    remaining = [sector for sector in remaining if sector]
    if not remaining:
        return None
    options = []
    for order in permutations(remaining[0]):
        distance = yield_score = 0.
        at = start
        for stop in order:
            distance += walking_distance(at, stop.point)
            yield_score += rates.get(stop.name, 0) / (1 + distance)
            at = stop.point
        if len(remaining) > 1:
            distance += min(walking_distance(at,s.point) for s in remaining[1])
        options.append((distance, -yield_score, order))
    shortest = min(value[0] for value in options)
    return min((value for value in options if value[0] <= shortest*1.06),
               key=lambda value:(value[1],value[0]))[2][0]


def prefer_west_first(start, visited, rates):
    def remaining_distance(west_first):
        at, seen, distance = start, set(visited), 0.
        while stop := next_stop(at, seen, rates, west_first=west_first):
            distance += walking_distance(at, stop.point)
            at = stop.point
            seen.add(stop.name)
        return distance
    return remaining_distance(True) <= remaining_distance(False)

# Edges of the reference map square are 1030 px apart at the fixed map zoom.
ANCHORS = (("south_gate_road", (515.5, 921.5)), ("center", (473, 495)), ("southwest", (204, 769)),
           ("southeast", (769, 794)), ("northwest", (275, 258)))
FIELD_SPEED = .0137


def arrow(pixels, center, *, refine_north=False):
    x, y = center
    area = pixels[y-30:y+30, x-30:x+30]
    hsv = cv2.cvtColor(area, cv2.COLOR_BGR2HSV)
    for low, high in (((14, 36, 217), (37, 180, 255)), ((10, 35, 175), (45, 235, 255))):
        bearing = arrow_mask(cv2.inRange(hsv, low, high), refine_north=refine_north)
        if bearing is not None:
            return bearing
    return None


def arrow_mask(mask, *, refine_north=False):
    approximation = cv2.CHAIN_APPROX_NONE if refine_north else cv2.CHAIN_APPROX_SIMPLE
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, approximation)
    body = sorted((c for c in contours if 100 <= cv2.contourArea(c) <= 450),
                  key=cv2.contourArea, reverse=True)
    if not body:
        return None
    main = body[0]
    mid = np.array(cv2.minEnclosingCircle(main)[0])
    tails = [(c, np.array(cv2.minEnclosingCircle(c)[0])) for c in contours if 12 <= cv2.contourArea(c) <= 82]
    tails = [(c, t) for c, t in tails if 7 < np.linalg.norm(mid-t) < 22]
    if len(tails) != 1:
        return None
    tail, tail_center = tails[0]
    diff = main.reshape(-1, 2) - tail_center
    dx, dy = diff[np.argmax(np.linalg.norm(diff, axis=1))]
    bearing = math.atan2(dx, -dy)
    if refine_north and abs(bearing) <= math.radians(22):
        # Use the whole rounded tip and the tail's area centroid. A single
        # compressed edge pixel can shift a 20 px lever arm several degrees.
        body_moments = cv2.moments(main)
        tail_moments = cv2.moments(tail)
        centroid = np.array([tail_moments[key] / tail_moments["m00"] for key in ("m10", "m01")])
        body_center = np.array([body_moments[key] / body_moments["m00"] for key in ("m10", "m01")])
        outline = main.reshape(-1, 2)
        projection = outline @ (body_center - centroid)
        tip = outline[projection >= np.percentile(projection, 92)].mean(axis=0)
        dx, dy = tip - centroid
        refined = math.atan2(dx, -dy)
        if abs(refined - bearing) <= math.radians(8):
            return refined
    return bearing


def direction_marker(pixels, center):
    x, y = center
    patch = cv2.cvtColor(pixels[y-43:y+44, x-43:x+44], cv2.COLOR_BGR2GRAY)
    circles = cv2.HoughCircles(patch, cv2.HOUGH_GRADIENT, 1, 22,
                               param1=76, param2=21, minRadius=23, maxRadius=31)
    return circles is not None and any(math.hypot(cx-43, cy-43) < 14 for cx, cy, _ in circles[0])


def camp_fix(pixels):
    origins = []
    for name, (dx, dy) in ANCHORS:
        match = locate(pixels, name, (0, 0, 1920, 1080), minimum=.87)
        if match:
            origins.append((match[0] - dx, match[1] - dy))
    if not origins or any(math.dist(origins[0], other) > 10 for other in origins[1:]):
        return None
    x, y = np.median(origins, axis=0)
    # On a freshly zoomed or dragged map the player need not be centered. Search
    # only inside the registered field and require the arrow's two-piece shape.
    left, top = max(120, round(x-40)), max(74, round(y-30))
    right, bottom = min(1780, round(x+1080)), min(994, round(y+1640))
    if right <= left or bottom <= top:
        return None
    area = pixels[top:bottom, left:right]
    mask = cv2.inRange(cv2.cvtColor(area, cv2.COLOR_BGR2HSV), (14, 36, 217), (37, 180, 255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for c in contours:
        if not 100 <= cv2.contourArea(c) <= 450:
            continue
        (cx, cy), _ = cv2.minEnclosingCircle(c)
        center = (round(cx+left), round(cy+top))
        bearing = arrow(pixels, center)
        if bearing is not None and not direction_marker(pixels, center):
            candidates.append((((center[0]-x)/1030, (center[1]-y)/1030), bearing))
    if len(candidates) == 1:
        point, bearing = candidates[0]
        return tuple(float(v) for v in point), bearing
    return None


def camp_position(pixels):
    fix = camp_fix(pixels)
    return fix[0] if fix else None


async def position(game):
    # The zoom is retained in the field. Use the registered map directly after
    # a normal HUD frame; the general map opener handles other screens/zooms.
    ready = field_hud(reference(await game.frame(fresh=True)))
    fix = None
    if ready:
        await game.press("m", settle=.42)
        for _ in range(2):
            pixels = reference(await game.frame(fresh=True))
            fix = camp_fix(pixels)
            if fix is not None:
                break
            await asyncio.sleep(.2)
    if not ready or (fix is None and not await game.find("都市闲趣", (.03,.84,.18,.15), contains=True, fresh=True)):
        await open_map(game)
    try:
        if fix is None:
            fix = camp_fix(reference(await game.frame(fresh=True)))
        if fix is not None:
            point, game.overworld_map_heading = fix
            return point
        await game.tap(.05, .369)
        reopened = False
        for attempt in range(5):
            pixels = reference(await game.frame(fresh=True))
            fix = camp_fix(pixels)
            if fix is not None:
                point, game.overworld_map_heading = fix
                return point
            if attempt == 4:
                break
            if direction_marker(pixels, (960, 150)):
                await game.drag((.48, .18), (.48, .80), settle=.65)
            elif direction_marker(pixels, (960, 930)):
                await game.drag((.48, .70), (.48, .37), settle=.65)
            elif not reopened:
                # The slider zooms around the last map view (often the parked
                # bike). Reopening at this zoom recenters on the character.
                await game.press("Escape", settle=.55)
                await game.wait_map(timeout=8)
                await open_map(game)
                reopened = True
            else:
                break
        await game.capture_evidence("overworld_position_unknown")
        raise TaskError("overworld_position_unknown", "地图上的营区轮廓与角色位置未确认")
    finally:
        await game.press("Escape", settle=.55)
        # Shallow water or a sloping bank can hide the usual OCR key hints.
        # Health and the selected party portrait also identify the field.
        if not field_hud(reference(await game.frame(fresh=True))):
            await game.wait_map(timeout=8)


async def walk_fix(game, start, target, *, use_mini):
    if use_mini:
        first = None
        for index in range(3):
            pixels = reference(await game.frame(fresh=True))
            point = minimap_position(minimap(pixels)) if field_hud(pixels) else None
            if point is not None and math.dist(point, target) < .09:
                if (first is not None and math.dist(first, point) <= .012 and
                        math.dist(start, point) <= math.dist(start, target) + .065):
                    game.overworld_fix_source = "minimap"
                    return point
                first = point
            else:
                first = None
            if index < 2:
                await asyncio.sleep(.16)
    game.overworld_fix_source = "map"
    return await position(game)


async def heading(game):
    # A brief forward step aligns the avatar to the current camera after combat.
    await game.browser.input.hold("w", .20)
    for _ in range(3):
        await asyncio.sleep(.22)
        angle = arrow(reference(await game.frame(fresh=True)), MINIMAP_ARROW_CENTER)
        if angle is not None:
            return angle
    # At the south gate the purple location icon can overlap the minimap
    # pointer. The map has a second, independently registered player arrow.
    await game.capture_evidence("overworld_heading")
    await position(game)
    return game.overworld_map_heading


async def street_heading(game, point):
    x,y = map_pixel(point)
    if any(left-9 <= x <= right+9 and top-9 <= y <= bottom+9
           for left,top,right,bottom in BUILDINGS) or near_ne_bridge(point):
        pixels = reference(await game.frame(fresh=True))
        if climbing(controls(pixels)):
            await free_climb(game, point)
            pixels = reference(await game.frame(fresh=True))
        ring = cone_ring(minimap(pixels))
        angle = cone_bearing(ring, np.percentile(ring, 45))
        if angle is not None:
            return math.radians(angle)
    return await heading(game)


async def free_climb(game, point):
    x,y = map_pixel(point)
    if 243 <= x <= 461 and 244 <= y <= 480:
        await vault_fence(game)
    else:
        await release_wall(game)


async def walk_vector(game, start, end, bearing, *, speed=None):
    dx, dy = end[0]-start[0], end[1]-start[1]
    right = dx*math.cos(bearing) + dy*math.sin(bearing)
    forward = dx*math.sin(bearing) - dy*math.cos(bearing)
    parts = sorted(((abs(right), "d" if right > 0 else "a"),
                    (abs(forward), "w" if forward > 0 else "s")), reverse=True)
    (long, primary), (short, secondary) = parts
    control = game.browser.input
    if speed is None:
        speed = getattr(game, "overworld_walk_speed", FIELD_SPEED)
    await control.key_down(primary)
    try:
        if short > .0007:
            await control.hold(secondary, short * math.sqrt(2) / speed)
        await asyncio.sleep((long - short) / speed)
    finally:
        await control.key_up(primary)


def on_south_approach(point):
    x, y = point
    return abs(x-GATE[0]) < .13 and .95 < y < 1.48


async def approach_gate(game, at):
    for _ in range(3):
        road, _ = nearest_road(at)
        # The fixed approach sometimes finishes just inside the gate. This is
        # already the first patrol road; walking back to the POI would lose it.
        inside = (.894 <= at[1] <= GATE[1] and abs(at[0] - GATE[0]) < .056
                  and math.dist(at, road) <= .035)
        if math.dist(at, GATE) <= .038 or inside:
            return at
        if not on_south_approach(at):
            break
        bearing = await heading(game)
        await walk_vector(game, at, GATE, bearing)
        at = await position(game)
    raise TaskError("overworld_entrance_missed", "未在废弃演训场南门确认当前位置",
                    details={"position": list(at)})


NE_RAMP = atlas(589, 282)
NE_BANK = (.857, .472)
NE_BANK_ROAD = atlas(583, 343)


def near_ne_bridge(point):
    return .766 <= point[0] <= .932 and .150 <= point[1] <= .503


def measured_walk_speed(speed, start, points, actual):
    # Estimate forward speed only on near-straight, unobstructed road legs.
    # Knockbacks, tight corners and short heading-alignment steps are excluded.
    target = points[-1]
    dx, dy = target[0]-start[0], target[1]-start[1]
    length = math.hypot(dx, dy)
    if length < .065 or sum(math.dist(a,b) for a,b in zip([start,*points],points)) > length*1.08:
        return speed
    ax, ay = actual[0]-start[0], actual[1]-start[1]
    scale = (ax*dx + ay*dy) / length**2
    side = abs(ax*dy - ay*dx) / length**2
    if not .80 <= scale <= 1.30 or side > .20:
        return speed
    return min(FIELD_SPEED*1.24, max(FIELD_SPEED*.85, speed * (1 + .30*(scale-1))))


async def step_around(game, start, target, bearing, attempt):
    dx, dy = target[0]-start[0], target[1]-start[1]
    length = max(math.hypot(dx, dy), .001)
    side = (.011 if attempt % 2 else -.017) / length
    aside = start[0]-dy*side, start[1]+dx*side
    await walk_vector(game, start, aside, bearing)
    forward = (aside[0] + dx*.013/length, aside[1] + dy*.013/length)
    # Hold the walking direction through one short hop, releasing both on cancellation.
    walk = asyncio.create_task(walk_vector(game, aside, forward, bearing))
    try:
        await asyncio.sleep(.10)
        await game.browser.input.hold("Space", .08)
        await walk
    finally:
        walk.cancel()
        await asyncio.gather(walk, return_exceptions=True)


async def walk_to_stop(game, stop, start, watch, fight, checkpoint, *, make_leg=next_leg, radius=.033):
    stalls = 0
    bypass = []
    ramp_checked = stop.point != NE_BRIDGE
    recoveries = 0
    last_street_fix = None
    fence_retries = 0
    while bypass or not ramp_checked or math.dist(start, stop.point) > radius:
        if not ramp_checked and math.dist(start, NE_RAMP) <= .035:
            ramp_checked = True
        if bypass:
            points = [bypass[0]]
        else:
            goal = stop.point if ramp_checked else NE_RAMP
            points = make_leg(start, goal)
        target = points[-1]
        game.overworld_walk_target = target
        bank_street = target in FENCE_BENDS or (target == WEST_BANK and start[0] < .80) or (
            410 <= map_pixel(start)[0] <= 526 and 270 <= map_pixel(start)[1] <= 342
            and stop.point == CENTRAL_EAST)
        if bank_street:
            road, _ = nearest_road(start)
            if math.dist(start, road) <= .022 and not bypass:
                last_street_fix = start
            game.ctx.log(f"西岸围栏外沿道路行走，从 ({start[0]:.3f}, {start[1]:.3f}) "
                         f"前往弯点 ({target[0]:.3f}, {target[1]:.3f})")
        bearing = await street_heading(game, start)

        async def traverse():
            previous = start
            for p in points:
                await walk_vector(game, previous, p, bearing)
                previous = p

        movement = asyncio.create_task(traverse())
        try:
            observed = await watch(game, movement)
        finally:
            if not movement.done():
                movement.cancel()
            await asyncio.gather(movement, return_exceptions=True)
        engaged = observed is True or observed == "enemy"
        if observed == "climbing":
            await free_climb(game, start)
        if engaged:
            game.overworld_encounter_leg = {"last_fix": list(start), "toward": list(target)}
            if not await fight():
                return start
        actual = await walk_fix(game, start, target, use_mini=not observed and not bypass)
        if not observed and not bypass and not stalls and make_leg is next_leg and not near_ne_bridge(start):
            speed = getattr(game, "overworld_walk_speed", FIELD_SPEED)
            game.overworld_walk_speed = measured_walk_speed(speed, start, points, actual)
        await checkpoint(actual)
        miss = math.dist(actual, target)
        if bypass and miss <= .032:
            bypass.pop(0)
        if observed == "climbing" or (observed == "blocked" and stalls and near_ne_bridge(actual)):
            if near_ne_bridge(actual) and recoveries < 2:
                game.ctx.log("东北桥下脱困：沿草坡退回东岸道路，再从桥端坡道接近目标")
                bypass = [p for p in (NE_BANK, NE_BANK_ROAD) if math.dist(actual, p) > .021]
                ramp_checked = stop.point != NE_BRIDGE
                recoveries += 1
                start, stalls = actual, 0
                continue
        if not engaged and miss > .035:
            game.ctx.log(f"{stop.name}场内校正：当前 ({actual[0]:.3f}, {actual[1]:.3f})，"
                         f"本段目标 ({target[0]:.3f}, {target[1]:.3f})，重新接入道路")
        if observed in ("blocked", "climbing") or (
                not engaged and miss > .035 and math.dist(start, target) - miss < .015):
            stalls += 1
            if stalls >= 4:
                raise TaskError("overworld_route_blocked", f"{stop.name}前的路段仍有障碍，保留现场位置",
                                details={"point": list(actual), "expected": list(target)})
            if (bank_street and last_street_fix and fence_retries < 2 and not bypass
                    and math.dist(last_street_fix, actual) > .024):
                # Re-use the entrance we actually walked through. The closest
                # projected street can lie on the other side of the same fence.
                bypass = [last_street_fix]
                fence_retries += 1
                game.ctx.log("西岸围栏阻断，退回刚确认的道路，再沿弯道接回")
                start = actual
                continue
            x,y = map_pixel(actual)
            if any(left-5 <= x <= right+5 and top-5 <= y <= bottom+5
                   for left,top,right,bottom in BUILDINGS):
                bypass, _ = road_entry(actual)
                bypass = [p for p in bypass if math.dist(p, actual) > .007]
                if bypass:
                    game.ctx.log(f"{stop.name}贴近建筑，先退出建筑边线，再沿街道续走")
                    start = actual
                    continue
            game.ctx.log(f"{stop.name}步行受阻，侧移半步" + ("绕开桥墩" if near_ne_bridge(actual) else "并短跳一次"))
            bearing = await street_heading(game, actual)
            if near_ne_bridge(actual):
                # Jumping against the piers reattaches the character to the wall.
                await walk_vector(game, actual, (actual[0]+.012, actual[1]+.010), bearing)
            else:
                await step_around(game, actual, target, bearing, stalls)
                if climbing(controls(reference(await game.frame(fresh=True)))):
                    await free_climb(game, actual)
            game.overworld_fix_source = "map"
            actual = await position(game)
            await checkpoint(actual)
        else:
            stalls = 0
        start = actual
    return start
