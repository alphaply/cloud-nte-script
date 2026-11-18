"""Observe the LG1 stair emitters and the two timed corridor gates from a standstill."""

import asyncio
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.browser import TaskError

# Crops in the same 1920 x 1080 space as VideoTileSource. Classifiers work at
# half that scale. Exclude portraits, red patrol spots on the floor and HUD.
STAIR_REGION = (1040, 0, 660, 600, 0, 0, 330, 300)
CORRIDOR_REGION = (0, 0, 1920, 800, 0, 0, 960, 400)
PATROL_REGION = (1010, 584, 720, 340, 0, 0, 360, 170)
OFFICE_DOOR_REGION = (748, 362, 428, 364, 0, 0, 214, 182)
# Floor ahead of the office desks, in 480-wide reference coordinates.
STAIR_LANE_REGION = (300, 592, 1060, 260, 0, 0, 265, 65)
GALLERY_CORRIDOR_REGION = (844, 368, 464, 204, 0, 0, 116, 51)
GATE_NAMES = {"stairs": "楼梯口", "corridor_1": "走廊第一道", "corridor_2": "走廊第二道"}


def _sockets(scene, max_width=32, max_height=30):
    """Centers of small red/purple emitter housings, including unlit ones."""
    h, s, _ = cv2.split(cv2.cvtColor(scene, cv2.COLOR_BGR2HSV))
    b, g, r = cv2.split(scene.astype(np.int16))
    mask = ((r > 35) & (r > g + 12) & (r > b * .92)
            & ((h < 9) | (h > 145)) & (s > 58)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    return [(int(x + w // 2), int(y + h // 2)) for x, y, w, h, area in stats[1:]
            if 4 <= w <= max_width and 4 <= h <= max_height and area >= 15]


def _runs(values):
    indices = np.flatnonzero(values)
    return np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1) if indices.size else []


def stair_state(scene):
    # From the office corner a pillar can hide all but a sliver of the beams.
    # Three regularly spaced dark sockets on that pillar positively identify
    # an open staircase. A blank wall is never evidence of an open gate.
    scene = scene[:STAIR_REGION[-1], 48:STAIR_REGION[-2]]
    b, g, r = cv2.split(scene.astype(np.int16))
    # Unlit housings reflect red patrol light. Only the beam cores stay this
    # bright across several heights, even through a narrow gap in the pillar.
    bright = ((r > 210) & (r - g > 55) & (r - b > 25)).astype(np.uint8)
    for x in range(0, scene.shape[1], 8):
        rows = _runs(np.any(bright[:, x:x + 12], axis=1))
        if len([row for row in rows if len(row) >= 2]) >= 3:
            return "lit"
    sockets = _sockets(scene)
    for (x, y), (xx, yy), (xxx, yyy) in combinations(sorted(sockets, key=lambda p: p[1]), 3):
        if (max(x, xx, xxx) - min(x, xx, xxx) <= 6 and 40 <= yy - y <= 115
                and abs((yyy - yy) - (yy - y)) <= 8):
            return "clear"
    return "unknown"


def corridor_lamps(scene, gate):
    # The symmetry and spacing of the two wall lamps distinguish the two
    # stops. The office stair landing also has red sockets, but no such pair.
    b, g, r = cv2.split(scene[:250])
    white = ((b > 157) & (g > 213) & (r > 213)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(white)
    lamps = [(int(x + w // 2), int(y + h // 2), int(h)) for x, y, w, h, area in stats[1:]
             if 4 <= w <= 95 and h >= 11 and 1.1 <= h / w <= 5 and area > .6 * w * h]
    min_span, max_span = (130, 360) if gate == "corridor_1" else (410, 920)
    for (x1, y1, h1), (x2, y2, h2) in combinations(lamps, 2):
        if (min_span <= abs(x1 - x2) <= max_span and abs((x1 + x2) / 2 - 480) < 65
                and abs(y1 - y2) < 8 and min(h1, h2) >= .7 * max(h1, h2)):
            left, right = sorted((x1, x2))
            return (left + right) // 2, right - left
    return None


@lru_cache(maxsize=1)
def _far_wall_templates():
    path = Path(__file__).parent / "assets" / "heist_lg1_corridor_far_wall.png"
    wall = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    return [(scale, cv2.resize(wall, None, fx=scale, fy=scale))
            for scale in (.78, .86, .94, 1., 1.08, 1.18, 1.28)]


def far_hall_center(scene):
    # Beyond the lamps, the fixed blue cornice and pipe over the safes come
    # into view at a larger scale. The corresponding patch in the first-gate
    # view is much smaller and cannot identify this stop.
    search = cv2.cvtColor(scene[45:229, 236:499], cv2.COLOR_BGR2GRAY)
    best, center = .78, None
    for scale, template in _far_wall_templates():
        scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, confidence, _, (x, _) = cv2.minMaxLoc(scores)
        if confidence > best:
            best, center = confidence, round(236 + x + 186 * scale)
    return center


def first_gate_geometry(center, span):
    return (max(30, round(330 - .9 * span)), round(246 + .18 * span),
            min(72, round(.32 * span)), center + round(.48 * span), center - round(.82 * span))


def first_gate_core_lit(scene, pose):
    high, low, width, right, left = first_gate_geometry(*pose)
    for x, y, band in ((right, high, 30), (left, low, 18)):
        b, g, r = cv2.split(scene[y - band:y + band, x:x + width].astype(np.int16))
        bright = (r >= 185) & (r - g > 35) & (r - b > 12)
        rows = bright.sum(axis=1) > .48 * width
        if np.any(rows[:-2] & rows[1:-1] & rows[2:]):
            return True
    return False


def corridor_state(scene, gate):
    lamps = corridor_lamps(scene, gate)
    if lamps:
        center, lamp_span = lamps
    elif gate == "corridor_2":
        center = far_hall_center(scene)
        if center is None:
            return "unknown"
    else:
        return "unknown"
    # Look for a narrow horizontal light on each emitter's side of the
    # runner. Light bouncing off the opposite gate can redden both walls.
    # It doesn't form a beam at the near emitter's height.
    def has_beam(x, y, width, height):
        strip = scene[y - 4:y + height + 4, x:x + width].astype(np.int16)
        b, g, r = cv2.split(strip)
        ridge = r[4:-4] - (r[:-8] + r[8:]) / 2
        b, g, r = b[4:-4], g[4:-4], r[4:-4]
        bright = ((r > 110) & (r - g > 28) & (r - b > 12) & (ridge > 12)).astype(np.uint8)
        lines = cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((1, 13), np.uint8))
        return np.any(lines.sum(axis=1) >= 16)

    if gate == "corridor_1":
        # Nearer to the gate its upper socket rises and the pair spreads
        # beyond the wall lamps. Keep each strip outside the far gate.
        high_y, low_y, width, right_x, left_x = first_gate_geometry(center, lamp_span)
        min_span, max_span = 1.25 * lamp_span, 3.05 * lamp_span
        low_band = 18
    else:
        high_y = 211
        low_y, low_band = (305, 28) if lamps else (348, 40)
        width, right_x, left_x = 64, center + 65, center - 148
        min_span, max_span = 200, 490
    if (has_beam(right_x, max(4, high_y - 30), width, 60)
            or has_beam(left_x, low_y - low_band, width, 2 * low_band)):
        return "lit"
    # At the calibrated entrance the nearest pair can span over 560 px.
    # Use both actual sockets; the lit far gate remains visible between them.
    sockets = [(x + 60, y + 12) for x, y in _sockets(scene[12:400, 60:900], 55, 46)]
    for left, low in sockets:
        if left > center - 72 or abs(low - low_y) > low_band + 10:
            continue
        for right, high in sockets:
            span = right - left
            if (right > center + 72 and min_span <= span <= max_span and abs(high - high_y) < 32
                    and abs((left + right) / 2 - center) < 55 and abs((low - high) - .34 * span) < 14):
                return "clear"
    return "transition"


def patrol_depth(scene):
    """Lower edge of the right-hand red scan footprint, relative to its crop."""
    b, g, r = cv2.split(scene.astype(np.int16))
    purple = ((r - g > 16) & (b - g > 8) & (r > b * .68) & (r > 45)).astype(np.uint8)
    purple = cv2.morphologyEx(purple, cv2.MORPH_OPEN, np.ones((2, 11), np.uint8))
    purple = cv2.morphologyEx(purple, cv2.MORPH_CLOSE, np.ones((3, 9), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(purple)
    return max((int(y + h) for _, y, w, h, area in stats[1:]
                if w >= 32 and w >= 1.4 * h and area >= 110), default=None)


def stair_scan_footprint(floor):
    """Horizontal extent and depth of the scanner's lowest visible floor band."""
    if floor.size == 0:
        return None
    b, g, r = cv2.split(floor.astype(np.int16))
    red = ((r - g > 22) & (r - b > 6) & (r > 58)).astype(np.uint8)
    lines = cv2.morphologyEx(red, cv2.MORPH_OPEN, np.ones((1, 8), np.uint8))
    rows = np.flatnonzero(lines.sum(axis=1) >= 21)
    if not rows.size:
        return None
    bottom = int(rows[-1])
    xs = np.nonzero(lines[max(0, bottom - 4):bottom + 1])[1]
    left, center, right = (np.percentile(xs, (3, 50, 97)).round().astype(int) + 75).tolist()
    if 23 <= right - left <= 155:
        return left, center, right, bottom + 148
    return None


def patrol_state(scene, position):
    if position == "gallery_exit":
        # The red carpet and exit sign are below this crop. Keep the aisle
        # to the right of the runner; her straw hat also contains red pixels.
        aisle = scene[:, 53:111]
        b, g, r = cv2.split(aisle.astype(np.int16))
        core = (r - g > 20) & (r - b > 13) & (r > 55)
        glow = (r - g > 12) & (r - b > 8) & (r > 32)
        if core.sum() > 400:
            return "near"
        if core.sum() < 75 and glow.sum() < 170 and aisle.std() > 4 and 7 < np.median(aisle) < 70:
            return "open"
        return "unknown"
    if position == "stair_lane":
        footprint = stair_scan_footprint(scene)
        if footprint is None:
            return "unknown"
        _, center, right, _ = footprint
        if center >= 244:
            return "near"
        return "open" if center <= 230 and right <= 280 else "approaching"
    b, g, r = cv2.split(scene.astype(np.int16))
    blue_floor = (b - r > 24) & (b - g > 8) & (b > 80)
    if position == "carpet":
        depth = patrol_depth(scene)
        if depth is not None:
            return "near" if depth >= 55 else "approaching"
        return "open" if blue_floor.mean() > .22 else "unknown"
    # Through the open office door the drone lights up the sill and the floor.
    # Ignore skin and the character's hat which can cover the doorway center.
    red = (r - g > 26) & (r - b > 5) & (b - g > 8) & (r > 65)
    if red.sum() > 420 and red.sum(axis=1).max() >= 28:
        return "near"
    if red.sum() < 260 and blue_floor[-55:].mean() > .07:
        return "open"
    return "unknown"


@asynccontextmanager
async def gate_view(route, region):
    async with route.observation_lock:
        layout, size = route.frames.layout, route.frames.size
        view, (width, height) = {"gate": region}, region[-2:]
        if region == CORRIDOR_REGION and route.on_checkpoint:
            # Record health from this same video frame for offline diagnosis.
            # Game decisions only read the gate above it.
            view["health_evidence"] = (765, 980, 405, 60, 0, height)
            height += 60
        elif region == STAIR_REGION:
            x, y, w, h, _, _, dw, dh = STAIR_LANE_REGION
            view["stair_floor"] = (x, y, w, h, 0, height, dw, dh)
            height += dh
            if route.on_checkpoint:
                view["stair_evidence"] = (0, 0, 1920, 1080, 0, height, 480, 270)
                width, height = 480, height + 270
        route.frames.layout, route.frames.size = view, (width, height)
        try:
            yield
        finally:
            route.frames.layout, route.frames.size = layout, size
            route.pixels = None


async def fresh_gate_frame(route):
    route.check()
    try:
        async with asyncio.timeout(1.5):
            frame = await route.frames.capture()
    except TimeoutError as exc:
        raise TaskError("heist_frame_stale", "办公层机关画面读取超时") from exc
    if frame is not None and (frame.source != "video_tiles" or time.monotonic() - frame.captured_at > .45):
        raise TaskError("heist_frame_stale", "办公层机关画面延迟过高")
    return frame


async def align_corridor_entrance(route):
    # Wait on the office side of the first riser. On the step itself a new
    # pulse can hit the stationary runner and invalidate the entire recording.
    await route.sleep(.30)
    corrected = False
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        frame = await fresh_gate_frame(route)
        if frame is not None:
            lamps = corridor_lamps(frame.pixels, "corridor_1")
            if lamps:
                _, span = lamps
                route.checkpoint(f"laser_entrance:span_{span}")
                if 165 <= span <= 186:
                    return span
                if corrected or span > 277:
                    break
                walk = min(1.35, .12 + 520 * abs(1 / span - 1 / 178))
                await route.send_key("w" if span < 165 else "s", down_time=walk)
                corrected = True
                await route.sleep(.45)
                continue
        await route.sleep(.055)
    raise TaskError("heist_laser_position_unconfirmed", "走廊第一道激光前的起步位置未确认",
                    details={"gate": "corridor_1"})


async def first_gate_runup(route, time_out):
    span = await align_corridor_entrance(route)
    # Perspective: travel distance is proportional to the change in inverse
    # lamp span. This is the extra W needed to reach the original crossing.
    runup = .09 + 520 * (1 / span - 1 / 232)
    deadline = time.monotonic() + time_out
    rising = dark_since = last_core = last_sockets = crossing_time = previous_at = None
    last_state = None
    while time.monotonic() < deadline:
        frame = await fresh_gate_frame(route)
        if frame is not None:
            at = frame.captured_at
            pose = corridor_lamps(frame.pixels, "corridor_1")
            if pose and abs(pose[1] - span) > 12:
                raise TaskError("heist_laser_position_unconfirmed", "走廊第一道等待位置已改变",
                                details={"gate": "corridor_1", "initial_span": span, "current_span": pose[1]})
            state = corridor_state(frame.pixels, "corridor_1") if pose else "unknown"
            if state != last_state:
                route.checkpoint(f"laser_corridor_1:{state}")
                last_state = state
            if state == "unknown" or (previous_at is not None and at - previous_at > .32):
                rising = dark_since = last_core = last_sockets = crossing_time = None
            previous_at = at
            if state == "clear":
                last_sockets = at
            # Reflections sometimes leave a thin line until the next bright
            # pulse. Time the actual core edges, while requiring independent
            # evidence of both unlit sockets in the measured cycle.
            energized = state == "lit" and first_gate_core_lit(frame.pixels, pose)
            if state != "unknown" and not energized:
                if dark_since is None:
                    dark_since = at
            elif energized:
                if dark_since is not None and at - dark_since >= .08:
                    crossing_time = None
                    if (rising is not None and last_core is not None and
                            last_sockets is not None and last_sockets >= rising):
                        period = at - rising
                        target = max(.65 * period, last_core - rising + .12)
                        if (1.70 <= period <= 2.30 and dark_since - rising >= .72
                                and target <= period - .25):
                            crossing_time = target
                    rising = at
                dark_since = None
                last_core = at
                if rising is not None and crossing_time is not None:
                    elapsed = at - rising
                    if max(.055, crossing_time - runup) <= elapsed < crossing_time - .15:
                        route.checkpoint("laser_runup:corridor_1")
                        route.game.ctx.log(f"粉爪：首门实测周期 {period:.2f} 秒，连续助跑穿门")
                        return runup
        await route.sleep(.035)
    raise TaskError("heist_laser_window_unconfirmed", "走廊第一道未测到完整亮灭周期",
                    details={"gate": "corridor_1", "last_frame_state": last_state})


async def wait_for_patrol(route, position, *, time_out=22):
    name, region = {"carpet": ("中央地毯", PATROL_REGION),
                    "door": ("办公室内侧", OFFICE_DOOR_REGION),
                    "stair_lane": ("办公桌与楼梯之间", STAIR_LANE_REGION),
                    "gallery_exit": ("藏品层一号出口走廊", GALLERY_CORRIDOR_REGION)}[position]
    if route.held or route.mouse_held or (route.pick and position == "carpet"):
        raise TaskError("heist_laser_not_stationary", f"{name}仍有输入")
    picking = route.pick
    if picking:
        await route.send_key_up("f")
    route.game.ctx.log(f"粉爪：在{name}等待巡逻扫描圈扫过")
    async with gate_view(route, region):
        deadline = time.monotonic() + time_out
        near_at = clear_at = last_at = None
        next_trace = 0.
        while time.monotonic() < deadline:
            frame = await fresh_gate_frame(route)
            if frame is not None:
                state = patrol_state(frame.pixels, position)
                if last_at is not None and frame.captured_at - last_at > .35:
                    near_at = clear_at = None
                last_at = frame.captured_at
                if route.on_checkpoint and last_at >= next_trace:
                    route.checkpoint(f"patrol_{position}:{state}")
                    next_trace = last_at + .5
                if state == "near":
                    near_at = last_at
                if state == "open" and near_at is not None and last_at - near_at < 3:
                    if clear_at is None:
                        clear_at = last_at
                    elif last_at - clear_at >= {"stair_lane": .12, "gallery_exit": .20}.get(position, .50):
                        break
                else:
                    clear_at = None
            await route.sleep(.055)
        else:
            raise TaskError("heist_patrol_unconfirmed", f"{name}未确认巡逻圈离开，停止横穿")
    route.checkpoint(f"patrol_passed:{position}")
    route.game.ctx.log(f"粉爪：{name}扫描圈已离开，继续固定路段")
    if picking:
        await route.send_key_down("f")


async def wait_for_laser_window(route, gate, *, time_out=12):
    name = GATE_NAMES[gate]
    stairs = gate == "stairs"
    if route.held or route.mouse_held or (route.pick and not stairs):
        raise TaskError("heist_laser_not_stationary", f"{name}激光前仍有输入")
    picking = route.pick
    if picking:
        await route.send_key_up("f")
    region = STAIR_REGION if stairs else CORRIDOR_REGION
    state = "missing"
    last_lit = None
    clear_at = previous_at = None
    route.game.ctx.log(f"粉爪：核对{name}激光")
    async with gate_view(route, region):
        if gate == "corridor_1":
            return await first_gate_runup(route, time_out)
        deadline = time.monotonic() + time_out
        while time.monotonic() < deadline:
            frame = await fresh_gate_frame(route)
            if frame is not None:
                # Never bridge a freeze, a camera shift or an occlusion.
                if previous_at is not None and frame.captured_at - previous_at > .32:
                    last_lit = clear_at = None
                previous_at = frame.captured_at
                sample = stair_state(frame.pixels) if stairs else corridor_state(frame.pixels, gate)
                if stairs and sample == "clear":
                    top = STAIR_REGION[-1]
                    footprint = stair_scan_footprint(frame.pixels[top:top + 65, :265])
                    if footprint:
                        left, _, right, bottom = footprint
                        if left < 241 and right > 235 and bottom >= 196 and right - left >= 55:
                            route.checkpoint("laser_stairs:scan_overlap")
                            raise TaskError("heist_stair_scan_overlap", "楼梯口扫描圈覆盖脚下，停止穿越")
                if state != sample:
                    route.checkpoint(f"laser_{gate}:{sample}")
                    state = sample
                if state == "lit":
                    last_lit, clear_at = frame.captured_at, None
                elif state == "clear" and (stairs or (last_lit is not None and frame.captured_at - last_lit < .48)):
                    if clear_at is not None and frame.captured_at - clear_at >= .055:
                        break
                    if clear_at is None:
                        clear_at = frame.captured_at
                else:
                    clear_at = None
                    if state == "unknown":
                        last_lit = None
            await route.sleep(.035)
        else:
            raise TaskError("heist_laser_window_unconfirmed", f"{name}未确认可通行窗口",
                            details={"gate": gate, "last_frame_state": state})
    route.checkpoint(f"laser_clear:{gate}")
    route.game.ctx.log(f"粉爪：{name}已确认熄灭，放行")
    if picking:
        await route.send_key_down("f")
