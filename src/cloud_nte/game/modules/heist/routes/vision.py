"""Read the browser equivalents of OK-NTE's heist labels."""

import base64
import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat.combat_hud import portrait_tiles, reference_frame
from cloud_nte.game.combat.combat_signals import switch_available
from cloud_nte.game.common.minimap import HEIST_EXIT_BOUNDS, heist_minimap_box, minimap_tile

ROOT = Path(__file__).with_name("assets")
EXIT1_PROMPT_REGION = (1184, 463, 200, 248)
REGIONS = {
    # OK-NTE lock-pick prompt at 1080p, expanded by 0.002 screen widths and 0.05 heights.
    "prompt": (1162, 522, 35, 136),
    # BaseNTETask.interac_box: 1.6 template widths by 6 template heights.
    "interactable": (1138, 443, 75, 293),
    # OK-NTE heist_lock_pick box, scaled about its center by 1.5 at 1920x1080.
    "lock": (1108, 523, 75, 96),
    "timer": (20, 274, 120, 90),
    "exit_message": (774, 498, 370, 84),
    "exit": (346, 220, 290, 180),
    "team": (916, 980, 98, 56),
    "close": (1740, 22, 180, 121),
    "dialog_skip": (1790, 27, 123, 79),
}
FEATURES = {
    "interactable": "interactable",
    "heist_interac_lock_pick": "prompt",
    "heist_timer": "timer",
    "heist_exit_panel": "exit",
    "health_bar_slash": "team",
    "close_button": "close",
    "skip_dialog": "dialog_skip",
}


def forced_logout_band(strip):
    # A stationary 44-pixel sample gates OCR of the exact two-clause notice.
    # The panel has a pale center with dark bands above and below.
    return bool(strip[:2].max() < 112 and strip[-2:].max() < 112 and strip[5:17].min() > 185
                and np.ptp(strip[5:17]) < 28)


def active_party_slot(portraits, shortcuts):
    selected, _, scores = portrait_tiles(portraits)
    if selected is not None:
        return selected
    # Two portraits can retain a pink crescent. The active shortcut alone
    # is dimmed while all three benched characters are available.
    available = [switch_available(crop) for crop in shortcuts]
    if available.count(True) == 3 and available.count(False) == 1:
        index = available.index(False)
        if scores[index] >= .12 and max(scores) - scores[index] < .08:
            return index + 1
    return None


@lru_cache(maxsize=1)
def templates():
    meta = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    images = {}
    for name, position in meta.items():
        image = cv2.imread(str(ROOT / f"{name}.png"))
        if image is None:
            raise ValueError(f"Missing OK-NTE template {name}")
        scale = 1920 / position["width"]
        interpolation = cv2.INTER_LINEAR if name == "heist_interac_lock_pick" else cv2.INTER_AREA
        images[name] = cv2.resize(image, None, fx=scale, fy=scale, interpolation=interpolation)
    return images


@lru_cache(maxsize=1)
def closed_exit_pattern():
    return cv2.imread(str(ROOT / "extraction_closed.png"), cv2.IMREAD_GRAYSCALE)


def exit_closed(tile):
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(gray, closed_exit_pattern(), cv2.TM_CCOEFF_NORMED))[1] >= .81


@lru_cache(maxsize=1)
def exit1_prompt_pattern():
    return cv2.imread(str(ROOT / "exit1_prompt.png"), cv2.IMREAD_GRAYSCALE)


def exit1_prompt_visible(tile):
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(gray, exit1_prompt_pattern(), cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= .75


@lru_cache(maxsize=1)
def exit1_map_marker():
    return cv2.imread(str(ROOT / "exit1_map_marker.png"))


def nearby_exit1_marker(pixels):
    # Coordinates use the 960x540 reference minimap, north up in the collection hall.
    frame = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    patch = exit1_map_marker()
    xmin, ymin = HEIST_EXIT_BOUNDS[:2]
    vicinity = minimap_tile(frame, heist_minimap_box())
    # A stationary exit icon spans either 15 or 16 pixels in recorded previews.
    for size, threshold in ((15, .76), (16, .78)):
        icon = patch if size == 15 else cv2.resize(patch, (size, size))
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(vicinity, icon, cv2.TM_CCOEFF_NORMED))
        if score >= threshold:
            return xmin + x + size // 2, ymin + y + size // 2


@lru_cache(maxsize=2)
def small_room_map_patch(stairs):
    name = "small_room_stairs_map.png" if stairs else "small_room_exit_map.png"
    return cv2.imread(str(ROOT / name), cv2.IMREAD_GRAYSCALE)


def small_room_map_offset(pixels, *, stairs=False):
    # These wall corners exclude the moving player arrow on the north-up LG2 minimap.
    x, y, mx, my = (47, 24, 10, 8) if stairs else (48, 28, 18, 14)
    patch = small_room_map_patch(stairs)
    h, w = patch.shape
    frame = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    box = heist_minimap_box((x-mx, y-my, x+w+mx, y+h+my))
    vicinity = cv2.cvtColor(minimap_tile(frame, box), cv2.COLOR_BGR2GRAY)
    _, score, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate(vicinity, patch, cv2.TM_CCOEFF_NORMED))
    if score >= .74:
        return left - mx, top - my


@lru_cache(maxsize=1)
def interaction_mask():
    rim = cv2.inRange(templates()["interactable"], (119, 71, 197), (133, 78, 221))
    return cv2.dilate(rim, np.ones((4, 4), np.uint8))


def match(pixels, name, threshold=.8):
    pattern = templates()[name]
    options = {}
    if name == "interactable":
        options["mask"] = interaction_mask()
        pattern = cv2.cvtColor(pattern, cv2.COLOR_BGR2GRAY)
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(pixels, pattern, cv2.TM_CCOEFF_NORMED, **options)
    np.nan_to_num(scores, copy=False, nan=-1, posinf=-1, neginf=-1)
    _, score, _, point = cv2.minMaxLoc(scores)
    if score >= threshold:
        return point[0] + pattern.shape[1] / 2, point[1] + pattern.shape[0] / 2


@lru_cache(maxsize=1)
def health_slash_mask():
    h, w = templates()["health_bar_slash"].shape[:2]
    mask = np.full((h, w), 255, np.uint8)
    # OK-NTE image_utils.mask_corners defaults to top-left and bottom-right.
    corners = [np.int32([(0, 0), (int(w * .5555), 0), (0, int(h * .8571))]),
               np.int32([(w, h), (int(w * (1 - .5555)), h), (w, int(h * (1 - .8571)))])]
    return cv2.fillPoly(mask, corners, 0)


def cankou_elevator_hud(team):
    pattern = templates()["health_bar_slash"]
    # is_in_team search bounds at 1080p, relative to the existing team tile.
    x, y, _, _ = REGIONS["team"]
    region = team[996 - y:1026 - y, 936 - x:987 - x]
    scores = cv2.matchTemplate(region, pattern, cv2.TM_CCOEFF_NORMED, mask=health_slash_mask())
    return bool(np.nan_to_num(scores, nan=-1, posinf=-1, neginf=-1).max() >= .7)


@lru_cache(maxsize=1)
def lobby_gate_lintel_patterns():
    lintel = cv2.imread(str(ROOT / "lobby_gate_lintel.png"), cv2.IMREAD_GRAYSCALE)
    return [(cv2.resize(lintel, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), 54 * s)
            for s in (.80, .86, .90, .94, .97, 1., 1.04, 1.08, 1.13, 1.20)]


def lobby_gate_right_edge(pixels):
    """Locate the right edge of the gate opening above the guard and the player."""
    frame = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    search = cv2.cvtColor(frame[15:190, 230:690], cv2.COLOR_BGR2GRAY)
    best, edge = .85, None
    for patch, right_jamb in lobby_gate_lintel_patterns():
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED))
        if score > best:
            best, edge = score, (230 + x + right_jamb) / 960
    return edge


@lru_cache(maxsize=1)
def lobby_lift_fan():
    return cv2.imread(str(ROOT / "lobby_lift_fan.png"), cv2.IMREAD_GRAYSCALE)


def lobby_lift_center(pixels):
    """Locate the brass fan over the first lift after the normal approach misses."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    upper = cv2.cvtColor(scene[:324], cv2.COLOR_BGR2GRAY)
    best, center = .82, None
    for scale in (.55, .62, .70, .78, .86, .93, 1., 1.08, 1.18, 1.30):
        patch = cv2.resize(lobby_lift_fan(), None, fx=scale, fy=scale)
        scores = cv2.matchTemplate(upper, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, _) = cv2.minMaxLoc(scores)
        if score > best:
            # The template is the right half of the fan; its hub is the door axis.
            best, center = score, (x - 11 * scale) / 960
    return center


def _red_lamp(pixels):
    hue, saturation, value = cv2.split(cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV))
    return np.where(((hue < 14) | (hue >= 168)) & (saturation > 75) & (value > 85), value, 0).astype(np.uint8)


@lru_cache(maxsize=1)
def lobby_locked_fan_patterns():
    fan = cv2.imread(str(ROOT / "lobby_locked_fan.png"))
    patterns = []
    for scale in (.17, .20, .24, .28, .33, .40, .48, .57, .68, .78, .86, .93, 1., 1.08, 1.17, 1.29, 1.4):
        patch = cv2.resize(fan, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        patterns.append((patch, _red_lamp(patch)))
    return patterns


def red_lift_center(pixels):
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)[:324, 36:916]
    lamps = _red_lamp(scene)
    best, center = .74, None
    for patch, lamp in lobby_locked_fan_patterns():
        _, shape, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(lamps, lamp, cv2.TM_CCOEFF_NORMED))
        if shape < .80:
            continue
        height, width = lamp.shape
        color = cv2.matchTemplate(scene[y:y + height, x:x + width], patch, cv2.TM_CCOEFF_NORMED).item()
        score = .7 * shape + .3 * color
        if score > best:
            best, center = score, (36 + x + width / 2) / 960
    return center


def _red_fan_components(scene):
    lamps = _red_lamp(scene)
    # Close the gaps between adjacent spokes only for the bounding boxes.
    mask = cv2.morphologyEx((lamps > 0).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return lamps, cv2.connectedComponentsWithStats(mask)[2][1:]


@lru_cache(maxsize=1)
def lobby_fan_spokes():
    patterns = []
    for name in ("lobby_locked_fan", "lobby_locked_plaque", "lobby_locked_plaque_side"):
        source = cv2.imread(str(ROOT / f"{name}.png"))
        for scale in (.57, 1.):
            patch = cv2.resize(source, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            lamps, components = _red_fan_components(patch)
            x, y, w, h, _ = max(components, key=lambda component: component[4])
            fan = cv2.resize(lamps[y:y + h, x:x + w], (42, 26), interpolation=cv2.INTER_AREA)
            patterns.extend((fan, cv2.flip(fan, 1)))
    return patterns


def _brass_lift_surround(scene, cx, cy, w, h):
    top = round(cy - 1.55 * h)
    if top < 0:
        return False
    above = scene[top:round(cy - .5 * h), max(0, round(cx - .58 * w)):round(cx + .58 * w)]
    b, g, r = cv2.split(above.astype(np.int16))
    return np.mean((g > b + 3) & (r > b + 4) & (g > 37)) >= .38


def locked_lobby_lift_center(pixels):
    # Used while searching from a distance. The other red fan in the same
    # room has an arched surround instead of the lift's brass plaque.
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    lamps, components = _red_fan_components(scene[:324, 36:916])
    best, center = .68, None
    for x, y, w, h, area in components:
        if not (12 <= w <= 176 and 7 <= h <= 120 and .68 < w / h < 3.05 and area > .4 * w * h):
            continue
        cx, cy = x + 36 + w / 2, y + h / 2
        if not _brass_lift_surround(scene, cx, cy, w, h):
            continue
        fan = cv2.resize(lamps[y:y + h, x:x + w], (42, 26), interpolation=cv2.INTER_AREA)
        score = max(cv2.matchTemplate(fan, pattern, cv2.TM_CCOEFF_NORMED).item() for pattern in lobby_fan_spokes())
        if score > best:
            best, center = score, float(cx / 960)
    return center


@lru_cache(maxsize=1)
def cleared_lobby_fan_patterns():
    front = cv2.imread(str(ROOT / "lobby_cleared_fan.png"))
    side = cv2.imread(str(ROOT / "lobby_cleared_fan_side.png"))
    distant = (.50, .60, .72, .85, 1., 1.18, 1.40, 1.65, 1.95, 2.30, 2.70)
    oblique = (.62, .75, .90, 1., 1.18, 1.40, 1.65, 1.95, 2.30)
    patterns = []
    for fan, scales, score, coverage in ((front, distant, .86, .70), (side, oblique, .88, .77),
                                         (cv2.flip(side, 1), oblique, .88, .77)):
        for scale in scales:
            patch = cv2.resize(fan, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            white = (patch.min(axis=2) > 171) & (np.ptp(patch, axis=2) < 49)
            patterns.append((patch[:, :, 0].copy(), white, score, coverage))
    return patterns


def _white_lamp(pixels):
    lo = pixels.min(axis=2)
    spread = np.ptp(pixels, axis=2)
    return np.where((lo > 215) & (spread < 28), lo, 0).astype(np.uint8)


def _white_fan_components(scene):
    lamps = _white_lamp(scene)
    mask = cv2.morphologyEx((lamps > 0).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    return lamps, cv2.connectedComponentsWithStats(mask)[2][1:]


@lru_cache(maxsize=1)
def cleared_fan_spokes():
    patterns = list(lobby_fan_spokes())
    for name in ("lobby_cleared_fan", "lobby_cleared_fan_side"):
        source = cv2.imread(str(ROOT / f"{name}.png"))
        lamps, components = _white_fan_components(source)
        x, y, w, h, _ = max(components, key=lambda component: component[4])
        fan = cv2.resize(lamps[y:y + h, x:x + w], (42, 26), interpolation=cv2.INTER_AREA)
        patterns.extend((fan, cv2.flip(fan, 1)))
    return patterns


def cleared_lobby_lift_center(pixels):
    """Locate the white fan on the brass lift door that unlocks when the guards fall."""
    full = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    scene = full[:324, 36:916]
    blue = scene[:, :, 0].copy()
    best, center = 0., None
    for patch, white, min_score, coverage in cleared_lobby_fan_patterns():
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(blue, patch, cv2.TM_CCOEFF_NORMED))
        if score <= max(best, min_score):
            continue
        height, width = patch.shape
        lamp = scene[y:y + height, x:x + width][white]
        if np.mean((lamp.min(axis=1) > 140) & (np.ptp(lamp, axis=1) < 60)) >= coverage:
            best, center = score, (36 + x + width / 2) / 960
    if center is not None:
        return center
    # Closer or brighter angles exceed the fixed template scale; match the white
    # radial spokes beneath the brass surround, mirroring locked_lobby_lift_center.
    lamps, components = _white_fan_components(scene)
    best_spoke = .72
    for x, y, w, h, area in components:
        if not (14 <= w <= 176 and 8 <= h <= 120 and .95 <= w / h <= 3.05 and area > .42 * w * h):
            continue
        cx, cy = x + 36 + w / 2, y + h / 2
        if not _brass_lift_surround(full, cx, cy, w, h):
            continue
        fan = cv2.resize(lamps[y:y + h, x:x + w], (42, 26), interpolation=cv2.INTER_AREA)
        score = max(cv2.matchTemplate(fan, pattern, cv2.TM_CCOEFF_NORMED).item() for pattern in cleared_fan_spokes())
        if score > best_spoke:
            best_spoke, center = score, float(cx / 960)
    return center


@lru_cache(maxsize=1)
def lobby_office_label():
    return cv2.imread(str(ROOT / "lobby_office_prompt.png"), cv2.IMREAD_GRAYSCALE)


def lobby_office_prompt(pixels):
    return _lift_prompt(pixels, lobby_office_label(), .79)


def _lift_prompt(pixels, label, threshold):
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    text = cv2.cvtColor(scene[226:355, 574:735], cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(text, label, cv2.TM_CCOEFF_NORMED))[1] >= threshold


@lru_cache(maxsize=None)
def _landmark(name, scale):
    patch = cv2.imread(str(ROOT / f"{name}.png"))
    return cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def _landmark_center(region, name, threshold, scales, *, x_offset=0):
    center = None
    for scale in scales:
        patch = _landmark(name, scale)
        w = patch.shape[1]
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(region, patch, cv2.TM_CCOEFF_NORMED))
        if score <= threshold:
            continue
        center, threshold = (x_offset + x + w / 2) / 960, score
    return center


def office_laser_wall(pixels):
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    # The lamp is directly ahead on the warm wall, above the gold patterned carpet.
    carpet = scene[454:486, 230:716].astype(np.int16)
    if np.mean((carpet[:, :, 2] - carpet[:, :, 0]) > 40) < .20:
        return False
    return _landmark_center(scene[:246, 190:880], "office_laser_wall_lamp", .84,
                            (.70, .85, 1., 1.17, 1.38, 1.50, 1.64)) is not None


def office_stair_post(pixels):
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    return _landmark_center(scene[90:372, 265:915], "office_stair_post", .86,
                            (.72, .85, 1., 1.15, 1.34), x_offset=265)


def collection_lift_prompt(pixels):
    return _lift_prompt(pixels, _lift_label("collection_lift_prompt"), .80)


@lru_cache(maxsize=None)
def _lift_label(name):
    return cv2.imread(str(ROOT / f"{name}.png"), cv2.IMREAD_GRAYSCALE)


def lift_force_open(pixels):
    return _lift_prompt(pixels, _lift_label("lift_force_open"), .80)


def extraction_confirm(pixels):
    # AutoHeistTask.exit_heist restricts find_confirm to this second-dialog box.
    x, y, right, bottom = (round(v * size) for v, size in
                           zip((.5359, .8139, .5852, .9062), (1920, 1080, 1920, 1080)))
    region = reference_frame(pixels)[y:bottom, x:right]
    for name in ("confirm_btn_1", "confirm_btn_2"):
        hit = match(region, name, .9)
        if hit:
            return (x + hit[0]) / 1920, (y + hit[1]) / 1080


def on_screen(pixels, name, threshold=.8):
    x, y, w, h = REGIONS[FEATURES[name]]
    screen = reference_frame(pixels)
    hit = match(screen[y:y + h, x:x + w], name, threshold)
    if hit:
        return (x + hit[0]) / 1920, (y + hit[1]) / 1080


@lru_cache(maxsize=1)
def xiaozhi_name_template():
    return cv2.imread(str(ROOT / "xiaozhi_name.png"), cv2.IMREAD_GRAYSCALE)


def xiaozhi_interaction(pixels):
    prompt = on_screen(pixels, "interactable", .7)
    if not prompt:
        return False
    x, y = round(prompt[0] * 1920), round(prompt[1] * 1080)
    screen = reference_frame(pixels)
    name = cv2.cvtColor(screen[y-22:y+22, x+14:x+92], cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(name, xiaozhi_name_template(), cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= .80


def intro_skip_button(tile):
    """Locate the final fast-forward button, including its pink hover state."""
    pattern = templates()["skip_dialog"]
    hit = match(tile, "skip_dialog", .80)
    if hit is None:
        gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
        glyph = cv2.cvtColor(pattern, cv2.COLOR_BGR2GRAY)
        _, score, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate(gray, glyph, cv2.TM_CCOEFF_NORMED))
        if score < .75:
            return None
        h, w = glyph.shape
        button = cv2.cvtColor(tile[top:top + h, left:left + w], cv2.COLOR_BGR2HSV)
        pink = cv2.inRange(button, (145, 65, 100), (178, 255, 255))
        if np.count_nonzero(pink) < .45 * w * h:
            return None
        hit = left + w / 2, top + h / 2
    x, y, _, _ = REGIONS["dialog_skip"]
    center = (x + hit[0]) / 1920, (y + hit[1]) / 1080
    if .958 <= center[0] <= .975 and .045 <= center[1] <= .072:
        return center


@lru_cache(maxsize=1)
def lock_orientations():
    # OK-NTE applies its white mask after resizing the feature to the game resolution.
    raw = cv2.imread(str(ROOT / "heist_lock_pick.png"))
    template = cv2.resize(raw, (50, 64), interpolation=cv2.INTER_LINEAR)
    white = cv2.inRange(template, (244, 244, 244), (255, 255, 255))
    x, y, w, h = cv2.boundingRect(white)
    glyph = white[y:y + h, x:x + w]
    patterns = []
    for angle in range(-180, 180, 2):
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
        cosine, sine = abs(matrix[0, 0]), abs(matrix[0, 1])
        rw, rh = round(h * sine + w * cosine), round(h * cosine + w * sine)
        matrix[0, 2] += (rw - w) / 2
        matrix[1, 2] += (rh - h) / 2
        rotated = cv2.warpAffine(glyph, matrix, (rw, rh), flags=cv2.INTER_NEAREST)
        x, y, tw, th = cv2.boundingRect(rotated)
        mask = rotated[y:y + th, x:x + tw]
        count = cv2.countNonZero(mask)
        if count >= 20:
            patterns.append(((mask > 0).astype(np.float32), count))
    return patterns


def lock_active(pixels):
    # AutoHeistTask.is_lock_pick_active and VisionMixin.find_rotated_template.
    scene = cv2.inRange(pixels, (244, 244, 244), (255, 255, 255))
    white = cv2.countNonZero(scene)
    if white < 20 or white > scene.size * .45:
        return False
    distance = np.minimum(cv2.distanceTransform(255 - scene, cv2.DIST_L2, 3), 6)
    near = (distance <= 2).astype(np.float32)
    best_score, best_coverage = -1, 0
    for mask, count in lock_orientations():
        if mask.shape[0] > scene.shape[0] or mask.shape[1] > scene.shape[1]:
            continue
        coverage = cv2.matchTemplate(near, mask, cv2.TM_CCORR) / count
        avg_distance = cv2.matchTemplate(distance, mask, cv2.TM_CCORR) / count
        scores = .7 * coverage + .3 * (1 - avg_distance / 6)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score, best_coverage = score, coverage[y, x]
    return bool(best_score >= .75 and best_coverage >= .65)


_ENEMY_BAR_FRAME = """() => {
    const video = document.querySelector('#gameVideo video');
    if (!video || video.readyState < 2) return null;
    const width = video.videoWidth, height = video.videoHeight;
    const left = Math.round(width * .0984);
    const w = Math.round(width * .8961) - left, h = Math.round(height * .8944);
    let canvas = video.__heistBarCanvas;
    if (!canvas) canvas = video.__heistBarCanvas = document.createElement('canvas');
    if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
    }
    const ctx = canvas.getContext('2d', {willReadFrequently:true});
    try {
        ctx.drawImage(video, left, 0, w, h, 0, 0, w, h);
        const image = ctx.getImageData(0, 0, w, h);
        const rgba = image.data;
        for (let p = 0; p < rgba.length; p += 4) {
            if (rgba[p] < 210 || rgba[p+1] < 20 || rgba[p+1] > 80 ||
                rgba[p+2] < 20 || rgba[p+2] > 100) {
                rgba[p] = rgba[p+1] = rgba[p+2] = 0;
            }
        }
        ctx.putImageData(image, 0, 0);
        return [width, height, canvas.toDataURL('image/png').split(',')[1]];
    } catch (error) {
        if (error.name === 'SecurityError') return null;
        throw error;
    }
}"""


async def video_enemy_bar(game, min_width):
    # Transmit only pixels eligible for the upstream red mask. The PNG is lossless.
    await game.checkpoint()
    sample = await game.browser.page.evaluate(_ENEMY_BAR_FRAME)
    if sample is None:
        pixels = (await game.frame(fresh=True)).pixels
        height, width = pixels.shape[:2]
        area = pixels[:round(height * .8944), round(width * .0984):round(width * .8961)]
    else:
        width, height, png = sample
        area = cv2.imdecode(np.frombuffer(base64.b64decode(png), np.uint8), cv2.IMREAD_COLOR)
    saturated = cv2.inRange(cv2.cvtColor(area, cv2.COLOR_BGR2HSV), (0, 190, 175), (179, 255, 255))
    red = cv2.inRange(area, (20, 20, 210), (100, 80, 255)) & saturated
    count, _, stats, _ = cv2.connectedComponentsWithStats(red)
    return any(width * min_width / 2560 <= w <= width * 200 / 2560
               and height * 4 / 1440 <= h <= height * 12 / 1440 and size >= w * h * .65
               for _, _, w, h, size in stats[1:count])


@lru_cache(maxsize=1)
def bank_steps_pattern():
    return cv2.imread(str(ROOT / "bank_front_steps.png"), cv2.IMREAD_GRAYSCALE)


def at_bank_front_steps(pixels):
    # From the leisure portal the stairs and fluted column pedestal are on
    # the left. Both fit in this crop without including the active character.
    scene = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360),
                       interpolation=cv2.INTER_AREA)
    area = scene[65:266, :316]
    for scale in (1., .94, 1.06):
        patch = cv2.resize(bank_steps_pattern(), None, fx=scale, fy=scale)
        if cv2.minMaxLoc(cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED))[1] >= .84:
            return True
    return False


@lru_cache(maxsize=1)
def bank_statue_pattern():
    return cv2.imread(str(ROOT / "bank_entrance_statue.png"), cv2.IMREAD_GRAYSCALE)


def bank_entrance_offset(pixels):
    """Horizontal error in the 640px view of the statue through the bank doors."""
    scene = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360),
                       interpolation=cv2.INTER_AREA)
    area = scene[:180]
    pattern = bank_statue_pattern()
    best_score, offset = .76, None
    for scale in (1., .9, 1.1, .8, 1.2):
        patch = cv2.resize(pattern, None, fx=scale, fy=scale)
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED))
        if score > best_score:
            best_score, offset = score, x + patch.shape[1] / 2 - 320
    return offset
