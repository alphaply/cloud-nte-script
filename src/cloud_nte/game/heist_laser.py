"""Observe the LG1 stair emitters and the two timed corridor gates from a standstill."""

import asyncio
import time
from collections import deque
from contextlib import asynccontextmanager
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from statistics import median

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
GALLERY_GATE_REGION = (0, 0, 1920, 1080, 0, 0, 960, 540)
GATE_NAMES = {"stairs": "楼梯口", "corridor_1": "走廊第一道", "corridor_2": "走廊第二道"}
# The office gates cycle in about two seconds. Require several full cycles
# of continuous, spatially confirmed light before treating the gate as locked.
LASER_LOCK_SECONDS = 9
MAX_SAMPLE_GAP = .35
FIRST_GATE_REFERENCE_PERIOD = 2.0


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
            if (right <= center + 72 or not min_span <= span <= max_span
                    or abs(high - high_y) >= 32 or abs((low - high) - .34 * span) >= 14):
                continue
            offset = center - (left + right) / 2
            if abs(offset) < 55:
                return "clear"
            # Beyond the second pair of lamps the doorway can be off-center
            # relative to the far wall. Check the wider pair observed there.
            if (gate == "corridor_2" and not lamps and 420 <= span <= 490
                    and 354 <= low <= 386 and .17 * span <= offset <= .28 * span):
                if (has_beam(left + 24, low - 6, 64, 12)
                        or has_beam(right - 88, high - 6, 64, 12)):
                    return "lit"
                return "clear"
    return "transition"


@lru_cache(maxsize=1)
def gallery_emitter_templates():
    path = Path(__file__).parent / "assets" / "heist_gallery_gate_emitters.png"
    sheet = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    return tuple(np.vsplit(pair, 2) for pair in np.hsplit(sheet, sheet.shape[1] // 28))


def gallery_lit_gate(scene):
    """Identify the same pair of powered emitters, away from the moving scan."""
    gray = cv2.cvtColor(scene[50:345], cv2.COLOR_BGR2GRAY)
    b, g, r = cv2.split(scene[:430].astype(np.int16))
    bright = ((r >= 216) & (r-g >= 23) & (r-b >= 27)).astype(np.uint8)
    for pair in gallery_emitter_templates():
        centers = []
        for template in pair:
            scores = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score < .79:
                break
            centers.append((x+14, 50+y+14))
        if len(centers) != 2:
            continue
        (x1, y1), (x2, y2) = centers
        if abs(x1-x2) > 34 or not 75 <= y2-y1 <= 172:
            continue
        if all(cv2.HoughLinesP(bright[max(0, y-85):y+86, max(0, x-150):x+151],
                               1, np.pi/180, 20, minLineLength=48, maxLineGap=5) is not None
               for x, y in centers):
            return tuple(centers)
    return None


def gallery_occluded_laser(scene):
    """The column can hide both sockets after the gallery safe crossing."""
    b, g, r = cv2.split(scene[65:330, :420].astype(np.int16))
    bright = ((r >= 216) & (r-g >= 23) & (r-b >= 27)).astype(np.uint8)
    lines = cv2.HoughLinesP(bright, 1, np.pi/180, 19, minLineLength=50, maxLineGap=5)
    if lines is None:
        return None
    rays = [(x2, y2, (y2-y1)/(x2-x1)) for x1, y1, x2, y2 in lines[:, 0]
            if x2-x1 >= 45 and 55 <= x2 <= 390 and abs(y2-y1) < .60*(x2-x1)]
    for (x1, y1, slope1), (x2, y2, slope2) in combinations(sorted(rays, key=lambda ray: ray[1]), 2):
        if abs(x1-x2) <= 25 and 19 <= y2-y1 <= 95 and slope1-slope2 >= .075:
            return ((int(x1), int(y1+65)), (int(x2), int(y2+65)))
    return None


def lit_start(since, previous_at, at, lit):
    if not lit:
        return None
    if since is None or not 0 < at-previous_at <= MAX_SAMPLE_GAP:
        return at
    return since


def check_laser_lock(route, gate, since, at):
    if since is not None and at-since >= LASER_LOCK_SECONDS:
        route.checkpoint(f"laser_locked:{gate}")
        raise TaskError("heist_laser_locked", "同一道激光门持续亮着，未出现熄灭窗口，退出本轮",
                        details={"gate": gate, "continuous_lit_seconds": round(at-since, 2)})


async def wait_for_gallery_laser(route, gate, *, time_out=12):
    if route.held or route.mouse_held:
        raise TaskError("heist_laser_not_stationary", "藏品层激光检查时仍有移动输入")
    picking = route.pick
    identify = gallery_lit_gate
    async with gate_view(route, GALLERY_GATE_REGION):
        for _ in range(3):
            frame = await fresh_gate_frame(route)
            if frame is not None:
                break
            await route.sleep(.055)
        if frame is None:
            return
        if route.on_checkpoint is not None:
            route.checkpoint(f"laser_gallery_scene:{gate}")
        original = identify(frame.pixels)
        if original is None and gate == "lg2_after_gallery_safes":
            identify = gallery_occluded_laser
            original = identify(frame.pixels)
        if original is None:
            return
        if picking:
            await route.send_key_up("f")
        route.game.ctx.log("粉爪：核对藏品层激光门是否周期熄灭")
        since = previous_at = frame.captured_at
        deadline = time.monotonic()+time_out
        while time.monotonic() < deadline:
            await route.sleep(.055)
            frame = await fresh_gate_frame(route)
            if frame is None:
                continue
            pose = identify(frame.pixels)
            if pose is None or any(abs(x-u) > 12 or abs(y-v) > 12
                                   for (x, y), (u, v) in zip(original, pose, strict=True)):
                break
            at = frame.captured_at
            since = lit_start(since, previous_at, at, True)
            check_laser_lock(route, gate, since, at)
            previous_at = at
    if picking:
        await route.send_key_down("f")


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
    except TimeoutError:
        return None
    if frame is None:
        return None
    if frame.source != "video_tiles":
        raise TaskError("heist_frame_stale", "激光机关需要可连续采样的实时视频")
    # Drop an old frame and wait in the current position. The callers'
    # deadlines and captured-at gaps still bound every crossing decision.
    if time.monotonic() - frame.captured_at > .45:
        return None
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
    rising = first_dark = last_core = last_dark = previous_at = None
    clear_seen = False
    cycles = deque(maxlen=3)
    missed_starts = 0
    locked_since = None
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
            energized = state == "lit" and first_gate_core_lit(frame.pixels, pose)
            locked_since = lit_start(locked_since, previous_at, at, energized)
            check_laser_lock(route, "corridor_1", locked_since, at)
            previous_at = at
            if state == "unknown":
                last_dark = None
            elif energized:
                if last_dark is not None:
                    next_rise = (last_dark + at) / 2 if 0 < at - last_dark <= .60 else None
                    if next_rise is not None and first_dark is not None:
                        dark_for = next_rise - first_dark
                        measured = rising is not None
                        period = next_rise - rising if measured else FIRST_GATE_REFERENCE_PERIOD
                        lit_for = period - dark_for
                        if 1.70 <= period <= 2.30 and .72 <= lit_for <= period - .35:
                            if measured:
                                cycles.append((period, lit_for))
                            # Beginning mid-pulse can still give a complete
                            # dark interval. Combine that with the observed
                            # two-second reference instead of waiting a cycle.
                            recent = cycles or [(period, lit_for)]
                            estimated_period = median(cycle[0] for cycle in recent)
                            earliest_cross = median(cycle[1] for cycle in recent) + .12
                            phase = max(.65 * estimated_period, earliest_cross)
                            launch = next_rise + phase - runup
                            timing = launch - time.monotonic()
                            route.checkpoint(
                                f"laser_cycle:corridor_1:{period:.3f}:{lit_for:.3f}:{timing:.3f}")
                            # Schedule one precise key-down using the observed
                            # phase and frame age. A late frame skips this cycle.
                            if phase <= estimated_period - .25 and timing >= -.10 and launch < deadline:
                                if timing > 0:
                                    await route.sleep(timing)
                                if time.monotonic() <= launch + .10:
                                    route.checkpoint("laser_runup:corridor_1")
                                    basis = "实测周期" if cycles else "实测基准周期"
                                    route.game.ctx.log(f"粉爪：首门{basis} {estimated_period:.2f} 秒，连续助跑穿门")
                                    return runup
                            missed_starts += 1
                    rising = next_rise
                last_dark = first_dark = None
                clear_seen = False
                last_core = at
            else:
                # A fading core can precede the sockets visibly darkening.
                # Require the independent dark view before measuring a rise.
                if first_dark is None and last_core is not None:
                    first_dark = (last_core + at) / 2 if at - last_core <= .60 else at
                clear_seen = clear_seen or state == "clear"
                if clear_seen:
                    last_dark = at
        await route.sleep(.035)
    raise TaskError("heist_laser_window_unconfirmed", "走廊第一道未测到完整亮灭周期",
                    details={"gate": "corridor_1", "last_frame_state": last_state,
                             "measured_cycles": len(cycles), "missed_starts": missed_starts})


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
    clear_hold = {"stair_lane": .12, "gallery_exit": .20}.get(position, .50)
    max_gap = .65 if position == "carpet" else .35
    async with gate_view(route, region):
        deadline = time.monotonic() + time_out
        near_at = clear_at = last_at = None
        next_trace = 0.
        while time.monotonic() < deadline:
            frame = await fresh_gate_frame(route)
            if frame is not None:
                state = patrol_state(frame.pixels, position)
                if last_at is not None and frame.captured_at - last_at > max_gap:
                    near_at = clear_at = None
                last_at = frame.captured_at
                if route.on_checkpoint and last_at >= next_trace:
                    route.checkpoint(f"patrol_{position}:{state}")
                    next_trace = last_at + .5
                if state == "near":
                    near_at = last_at
                if state == "open":
                    if clear_at is None:
                        clear_at = last_at
                    clear_for = last_at - clear_at
                    saw_pass = near_at is not None and last_at - near_at < 3
                    # The central patrol can remain outside the lane for an
                    # entire cycle. Let a sustained view of the clear floor
                    # release the crossing even when no close pass was seen.
                    if (saw_pass and clear_for >= clear_hold) or (position in {"carpet", "stair_lane", "gallery_exit"} and clear_for >= .90):
                        break
                else:
                    clear_at = None
            await route.sleep(.055)
        else:
            raise TaskError("heist_patrol_unconfirmed", f"{name}未确认巡逻圈离开，停止横穿")
    route.checkpoint(f"patrol_passed:{position}")
    message = "通道已确认可通行" if not saw_pass else "扫描圈已离开"
    route.game.ctx.log(f"粉爪：{name}{message}，继续固定路段")
    if picking:
        await route.send_key_down("f")


async def wait_for_laser_window(route, gate, *, time_out=None):
    name = GATE_NAMES[gate]
    stairs = gate == "stairs"
    if time_out is None:
        time_out = 20 if gate == "corridor_1" else 12
    if route.held or route.mouse_held or (route.pick and not stairs):
        raise TaskError("heist_laser_not_stationary", f"{name}激光前仍有输入")
    picking = route.pick
    if picking:
        await route.send_key_up("f")
    region = STAIR_REGION if stairs else CORRIDOR_REGION
    state = "missing"
    last_lit = None
    clear_at = previous_at = None
    locked_since = None
    previous_first_pose = None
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
                sample = stair_state(frame.pixels) if stairs else corridor_state(frame.pixels, gate)
                at = frame.captured_at
                if gate == "corridor_2" and sample == "unknown":
                    pose = corridor_lamps(frame.pixels, "corridor_1")
                    first_confirmed = (pose is not None and 186 < pose[1] <= 277
                                       and corridor_state(frame.pixels, "corridor_1") in {"lit", "clear"})
                    if first_confirmed:
                        if previous_first_pose is not None:
                            seen_at, span = previous_first_pose
                            if 0 < at - seen_at <= .60 and abs(pose[1] - span) <= 12:
                                if at - seen_at >= .07:
                                    route.checkpoint("laser_corridor_1_short")
                                    raise TaskError("heist_corridor_1_short", "还在走廊第一道激光前，尚未到达第二道",
                                                    details={"gate": "corridor_1", "lamp_span": pose[1]})
                            else:
                                previous_first_pose = None
                        if previous_first_pose is None:
                            previous_first_pose = at, pose[1]
                    else:
                        previous_first_pose = None
                else:
                    previous_first_pose = None
                locked_since = lit_start(locked_since, previous_at, at, sample == "lit")
                check_laser_lock(route, gate, locked_since, at)
                previous_at = at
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
