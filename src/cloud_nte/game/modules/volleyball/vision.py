"""Locate volleyball controls in the shared 1920×1080 game reference."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ASSETS = Path(__file__).with_name("assets")
REFERENCE_WIDTH, REFERENCE_HEIGHT = 1920, 1080
TEMPLATE_SOURCE_WIDTH, TEMPLATE_SOURCE_HEIGHT = 2560, 1440

# 1080p search bounds, including layout variation of the weekly team panel.
REGIONS = {
    "exit_1": (8, 13, 118, 105),
    "exit_2": (8, 13, 118, 105),
    "next": (22, 735, 172, 878),
    "restart": (22, 818, 172, 975),
    "wc_next": (22, 818, 172, 975),
    "wc_start": (570, 825, 930, 1072),
    "empty_player": (120, 488, 945, 870),
    "star": (1781, 542, 1869, 744),
}

# Minimal 1920x1080 tiles matching OK-NTE's exit icon, cyan SPACE spike ring, and serve strip.
VOLLEYBALL_TILES = {
    "exit": (6, 10, 120, 100),
    "ring": (1644, 918, 110, 80),
    "serve": (1814, 434, 44, 142),
    "strike": (1796, 704, 36, 58, 18, 29),
}
COURT_BOUNDS = (
    58 / REFERENCE_WIDTH, 660 / REFERENCE_HEIGHT, 1140 / REFERENCE_WIDTH, 380 / REFERENCE_HEIGHT
)


@dataclass(frozen=True)
class RallyHudState:
    in_rally: bool
    serve_active: bool
    rally_active: bool
    pre_spike: bool
    airborne_spike: bool
    block_active: bool
    player_pos: tuple[float, float] | None = None


@lru_cache(maxsize=8)
def _source_template(name):
    prefix = name if name.startswith("exit_") else "volleyball_" + name
    path = next(ASSETS.glob(f"{prefix}_{TEMPLATE_SOURCE_WIDTH}x{TEMPLATE_SOURCE_HEIGHT}_*.png"))
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


@lru_cache(maxsize=64)
def template(name, width, height):
    return cv2.resize(
        _source_template(name), None,
        fx=width / TEMPLATE_SOURCE_WIDTH, fy=height / TEMPLATE_SOURCE_HEIGHT,
        interpolation=cv2.INTER_AREA,
    )


@lru_cache(maxsize=16)
def exit_mask(name, width, height):
    original = _source_template(name)
    white = cv2.inRange(original, (227, 226, 226), (247, 246, 246))
    mask = cv2.dilate(white, np.ones((5, 5), np.uint8))
    shape = template(name, width, height).shape
    return cv2.resize(mask, (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST)


def markers(frame, name):
    height, width = frame.shape[:2]
    x, y, right, bottom = REGIONS[name]
    left, top = round(x * width / REFERENCE_WIDTH), round(y * height / REFERENCE_HEIGHT)
    area = frame[
        top : round(bottom * height / REFERENCE_HEIGHT),
        left : round(right * width / REFERENCE_WIDTH),
    ]
    icon = template(name, width, height)
    h, w = icon.shape[:2]
    is_exit = name.startswith("exit_")
    mask = exit_mask(name, width, height) if is_exit else None
    scores = cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED, mask=mask)
    if is_exit:
        np.nan_to_num(scores, copy=False, nan=0, posinf=0, neginf=0)
    hits = []
    for _ in range(3 if name == "star" else 1):
        _, best, _, (px, py) = cv2.minMaxLoc(scores)
        if best < (0.70 if is_exit else 0.80):
            break
        if name == "star":
            patch = cv2.cvtColor(area[py : py + h, px : px + w], cv2.COLOR_BGR2HSV)
            if np.mean(cv2.inRange(patch, (12, 85, 145), (42, 255, 255)) > 0) < 0.20:
                scores[
                    max(0, py - h // 2) : py + h // 2 + 1, max(0, px - w // 2) : px + w // 2 + 1
                ] = -1
                continue
        hits.append(((left + px + w / 2) / width, (top + py + h / 2) / height))
        scores[max(0, py - h // 2) : py + h // 2 + 1, max(0, px - w // 2) : px + w // 2 + 1] = -1
    return hits


def color_ratio(frame, bounds, low, high):
    height, width = frame.shape[:2]
    x, y, r, b = bounds
    area = frame[int(y * height) : int(b * height), int(x * width) : int(r * width)]
    return float(np.mean(cv2.inRange(area, low, high) > 0))


CAMERA_MODES = {
    "player": "主控视角",
    "far": "主控固定远视角",
    "ball": "排球视角",
    "ball_receive": "排球视角",
}


def camera_landmarks(frame):
    """Two background patches from the rookie court, outside the players, HUD and toast."""
    h, w = frame.shape[:2]
    patches = []
    for x, y, right, bottom in ((0.035, 0.21, 0.30, 0.36), (0.72, 0.12, 0.91, 0.35)):
        patch = frame[round(y * h) : round(bottom * h), round(x * w) : round(right * w)]
        patches.append(cv2.resize(patch, (96, 48), interpolation=cv2.INTER_AREA))
    return np.vstack(patches)


@lru_cache(maxsize=4)
def camera_reference(mode):
    return cv2.imdecode(
        np.frombuffer((ASSETS / f"camera_{mode}.png").read_bytes(), np.uint8), cv2.IMREAD_COLOR
    )


def court_camera(frame):
    patches = camera_landmarks(frame)
    for mode, label in CAMERA_MODES.items():
        reference = camera_reference(mode)
        if all(
            cv2.matchTemplate(patch, ref, cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.83
            for patch, ref in zip(np.vsplit(patches, 2), np.vsplit(reference, 2))
        ):
            return label
    return None


def serving(frame):
    white = ((244, 244, 244), (255, 255, 255))
    upper = color_ratio(frame, (0.947, 0.405, 0.965, 0.419), *white)
    lower = color_ratio(frame, (0.947, 0.514, 0.965, 0.530), *white)
    return upper > lower


def near_server_has_ball(frame):
    """In ball view a near-side serve opens on the ball at the server's hip."""
    h, w = frame.shape[:2]
    hand = frame[round(h * 80 / 270):round(h * 156 / 270),
                 round(w * 216 / 480):round(w * 298 / 480)]
    tile = cv2.resize(hand, (82, 76), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    yellow = cv2.inRange(hsv, (18, 65, 100), (37, 255, 255))
    blue = cv2.inRange(hsv, (100, 90, 30), (141, 255, 255))
    stripes = cv2.bitwise_and(yellow, cv2.dilate(blue, np.ones((11, 11), np.uint8)))
    # Require both stripes in a ball-sized patch. A ball across the net is too small.
    count = cv2.boxFilter((stripes > 0).astype(np.uint8), cv2.CV_16U, (20, 20),
                          normalize=False, borderType=cv2.BORDER_CONSTANT)
    visible = int(count.max())
    if visible < 7:
        return False
    if visible >= 48:
        return True
    # Hair can hide most of the ball. In the near service close-up this
    # patch beside the hand is sky. The receiving view shows the net/court.
    backdrop = frame[round(h * 104 / 270):round(h * 143 / 270),
                     round(w * 284 / 480):round(w * 320 / 480)]
    sky = cv2.cvtColor(cv2.resize(backdrop, (36, 39), interpolation=cv2.INTER_AREA),
                       cv2.COLOR_BGR2HSV)
    sky_mask = cv2.inRange(sky, (100, 45, 118), (123, 255, 255))
    clouds = cv2.inRange(sky, (0, 0, 177), (179, 43, 255))
    return bool(np.mean((sky_mask | clouds) > 0) > 0.90)


def spike(frame):
    return (
        color_ratio(frame, (0.8562, 0.85, 0.9137, 0.9243), (167, 155, 71), (187, 175, 100)) > 0.06
    )


def strike_ready(tile):
    # In a manual jump both strike labels turn white before the SPACE legend dims.
    white = cv2.inRange(tile, (205, 205, 205), (255, 255, 255))
    return bool(np.mean(white[:10, :14] > 0) > 0.045 and np.mean(white[19:, 4:] > 0) > 0.045)


def spike_controls_active(frame):
    h, w = frame.shape[:2]
    x, y, width, height, tile_width, tile_height = VOLLEYBALL_TILES["strike"]
    area = frame[
        round(y * h / REFERENCE_HEIGHT) : round((y + height) * h / REFERENCE_HEIGHT),
        round(x * w / REFERENCE_WIDTH) : round((x + width) * w / REFERENCE_WIDTH),
    ]
    return strike_ready(cv2.resize(area, (tile_width, tile_height), interpolation=cv2.INTER_AREA))


def exit_in_tile(tile):
    """Detect the top-left exit icon in the 1920x1080 'exit' tile."""
    for name in ("exit_1", "exit_2"):
        icon = template(name, REFERENCE_WIDTH, REFERENCE_HEIGHT)
        if tile.shape[0] < icon.shape[0] or tile.shape[1] < icon.shape[1]:
            continue
        scores = cv2.matchTemplate(
            tile, icon, cv2.TM_CCOEFF_NORMED,
            mask=exit_mask(name, REFERENCE_WIDTH, REFERENCE_HEIGHT),
        )
        np.nan_to_num(scores, copy=False, nan=0, posinf=0, neginf=0)
        _, best, _, _ = cv2.minMaxLoc(scores)
        if best >= 0.70:
            return True
    return False


def ring_in_tile(tile):
    """Detect the cyan bottom-right SPACE jump-spike ring in the 'ring' tile."""
    return float(np.mean(cv2.inRange(tile, (167, 155, 71), (187, 175, 100)) > 0)) > 0.06


def player_court_position(court_tile):
    """Return normalized (px, py) of the controlled player's green foot ring, or None."""
    if court_tile.size == 0:
        return None
    hsv = cv2.cvtColor(court_tile, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (45, 50, 120), (85, 255, 255))
    ys, xs = np.nonzero(mask)
    if len(xs) < 10:
        return None
    h, w = court_tile.shape[:2]
    x0, y0, cw, ch = COURT_BOUNDS
    return (x0 + float(np.median(xs)) / w * cw, y0 + float(np.median(ys)) / h * ch)


def serve_in_tile(tile):
    """Detect OK-NTE serve-vs-receive white text ratio in the 1920x1080 'serve' tile."""
    if tile.size == 0 or tile.shape[0] < 138 or tile.shape[1] < 39:
        return False
    white = cv2.inRange(tile, (244, 244, 244), (255, 255, 255)) > 0
    upper = float(np.mean(white[3:19, 4:39]))
    lower = float(np.mean(white[121:138, 4:39]))
    return upper > lower


def read_rally_hud_from_tiles(tiles, *, check_exit=True):
    """Extract RallyHudState using OK-NTE's cyan SPACE ring and serve ratio (camera-agnostic)."""
    pre_spike = ring_in_tile(tiles.tile("ring"))
    serve_active = (not pre_spike) and serve_in_tile(tiles.tile("serve"))
    rally_active = not serve_active
    if check_exit:
        if not exit_in_tile(tiles.tile("exit")):
            return RallyHudState(False, False, False, False, False, False, None)
    return RallyHudState(
        in_rally=True,
        serve_active=serve_active,
        rally_active=rally_active,
        pre_spike=pre_spike,
        airborne_spike=strike_ready(tiles.tile("strike")),
        block_active=False,
        player_pos=None,
    )


def read_rally_hud_from_frame(frame):
    """Extract RallyHudState from a full BGR frame (fallback and offline validation)."""
    in_rally = bool(markers(frame, "exit_1") or markers(frame, "exit_2"))
    if not in_rally:
        return RallyHudState(False, False, False, False, False, False, None)
    pre_spike = spike(frame)
    serve_active = (not pre_spike) and serving(frame)
    return RallyHudState(
        in_rally=True,
        serve_active=serve_active,
        rally_active=not serve_active,
        pre_spike=pre_spike,
        airborne_spike=spike_controls_active(frame),
        block_active=False,
        player_pos=None,
    )


def settlement_won(frame):
    """Classify top-right WIN (gold) vs LOSE (cyan) banner color, or None if indeterminate."""
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    height, width = frame.shape[:2]
    banner = frame[
        round(0.08 * height) : round(0.26 * height), round(0.65 * width) : round(0.98 * width)
    ]
    if banner.size == 0:
        return None
    hsv = cv2.cvtColor(banner, cv2.COLOR_BGR2HSV)
    gold = float(np.mean(cv2.inRange(hsv, (18, 90, 160), (38, 255, 255)) > 0))
    cyan = float(np.mean(cv2.inRange(hsv, (90, 50, 160), (118, 255, 255)) > 0))
    if gold > 0.15 and gold > cyan:
        return True
    if cyan > 0.10 and cyan > gold:
        return False
    return None
