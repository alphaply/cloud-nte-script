"""Read the browser equivalents of OK-NTE's heist labels."""

import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat_hud import reference_frame

ROOT = Path(__file__).with_name("assets")
REGIONS = {
    "prompt": (1100, 459, 230, 263),
    "lock": (1060, 470, 300, 233),
    "timer": (20, 274, 120, 90),
    "exit": (346, 220, 290, 180),
    "team": (916, 980, 98, 56),
    "close": (1740, 22, 180, 121),
    "dialog_skip": (1790, 27, 123, 79),
}
FEATURES = {
    "interactable": "prompt",
    "heist_interac_lock_pick": "prompt",
    "heist_timer": "timer",
    "heist_exit_panel": "exit",
    "health_bar_slash": "team",
    "close_button": "close",
    "skip_dialog": "dialog_skip",
}


@lru_cache(maxsize=1)
def templates():
    meta = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    images = {}
    for name, position in meta.items():
        image = cv2.imread(str(ROOT / f"{name}.png"))
        if image is None:
            raise ValueError(f"Missing OK-NTE template {name}")
        scale = 1920 / position["width"]
        images[name] = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return images


@lru_cache(maxsize=1)
def interaction_mask():
    rim = cv2.inRange(templates()["interactable"], (114, 66, 190), (140, 86, 228))
    return cv2.dilate(rim, np.ones((4, 4), np.uint8))


def match(pixels, name, threshold=.8):
    pattern = templates()[name]
    color = pixels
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
    if name == "interactable" and score >= .58:
        return force_open_interaction(color, pixels, scores, pattern.shape, threshold)


def force_open_interaction(color, gray, rim_scores, rim_shape, threshold):
    # At two adjacent safes only a short-lived two-row prompt appears. Find
    # the text first, then verify the shape AND color of its own button.
    label = force_open_pattern()
    if gray.shape[0] < label.shape[0] or gray.shape[1] < label.shape[1]:
        return None
    _, label_score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, label, cv2.TM_CCOEFF_NORMED))
    if label_score < max(.80, threshold):
        return None
    h, w = rim_shape
    left = max(0, x - w - 5)
    top = max(0, y - (h - label.shape[0]) // 2 - 5)
    candidates = rim_scores[top:top + 11, left:left + 11]
    if not candidates.size:
        return None
    _, rim_score, _, (dx, dy) = cv2.minMaxLoc(candidates)
    if rim_score < .58:
        return None
    left, top = left + dx, top + dy
    hsv = cv2.cvtColor(color[top:top+h, left:left+w], cv2.COLOR_BGR2HSV)
    pink = cv2.inRange(hsv, (143, 80, 125), (178, 255, 255))
    if np.mean(pink[interaction_mask() > 0] > 0) >= .60:
        return left + w / 2, top + h / 2


def on_screen(pixels, name, threshold=.8):
    x, y, w, h = REGIONS[FEATURES[name]]
    screen = reference_frame(pixels)
    hit = match(screen[y:y + h, x:x + w], name, threshold)
    if hit:
        return (x + hit[0]) / 1920, (y + hit[1]) / 1080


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
    bright = cv2.inRange(templates()["heist_lock_pick"], (200, 200, 200), (255, 255, 255))
    side = int(np.hypot(*bright.shape)) + 4
    pad = np.zeros((side, side), dtype=np.uint8)
    y, x = ((side - length) // 2 for length in bright.shape)
    pad[y:y + bright.shape[0], x:x + bright.shape[1]] = bright
    center = (side / 2, side / 2)
    patterns = []
    for angle in range(0, 360, 8):
        rotated = cv2.warpAffine(pad, cv2.getRotationMatrix2D(center, angle, 1),
                                 (side, side), flags=cv2.INTER_NEAREST)
        x, y, w, h = cv2.boundingRect(rotated)
        patterns.append(rotated[y:y + h, x:x + w])
    return patterns


def lock_active(pixels):
    # The cloud encoder can obscure the rotating glyph while the lock's
    # stationary caption remains readable in the same video tile.
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    if any(cv2.minMaxLoc(cv2.matchTemplate(gray[145:, :205], label,
                                          cv2.TM_CCOEFF_NORMED))[1] >= .83
           for label in lock_captions()):
        return True
    # The lobby's lattice door is visible through the HUD. Crop the three
    # stationary characters out of the safe templates to exclude their backdrop.
    caption = gray[163:205, 37:138]
    if any(cv2.minMaxLoc(cv2.matchTemplate(caption, label[7:26, :62],
                                          cv2.TM_CCOEFF_NORMED))[1] >= .81
           for label in lock_captions()):
        return True
    # Compression blends the rotating tool with the iron lattice. A weaker
    # caption still identifies the animation together with its bright arc.
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(
        gray[140:, :220], lock_captions()[0], cv2.TM_CCOEFF_NORMED))
    if score >= .69:
        cx, cy = x + 34, y + 140 - 70
        yy, xx = np.ogrid[:gray.shape[0], :gray.shape[1]]
        radius = (xx-cx)**2 + (yy-cy)**2
        ring = (radius >= 44**2) & (radius <= 58**2)
        if np.count_nonzero(ring & (pixels.min(axis=2) > 190)) >= 95:
            return True
    bright = cv2.inRange(pixels, (221, 221, 221), (255, 255, 255))
    return any(cv2.minMaxLoc(cv2.matchTemplate(bright, pattern, cv2.TM_CCORR_NORMED))[1] >= .75
               for pattern in lock_orientations())


@lru_cache(maxsize=1)
def lock_captions():
    assets = ROOT.parent.parent / "assets"
    return [cv2.imread(str(assets / f"heist_unlocking{kind}_label.png"), cv2.IMREAD_GRAYSCALE)
            for kind in ("", "_glare", "_strong")]


@lru_cache
def entry_landmarks():
    folder = ROOT.parent.parent / "assets"
    return tuple(cv2.imread(str(folder / f"heist_lobby_entry_{name}.png"), cv2.IMREAD_GRAYSCALE)
                 for name in ("ceiling", "chair"))


def lobby_entry_open(pixels):
    """The reception ceiling and its chair must both be exposed through gate one."""
    gray = cv2.cvtColor(cv2.resize(pixels, (500, 281), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    ceiling, chair = entry_landmarks()
    for size in (1., .90, 1.10, .80, 1.20):
        upper = cv2.resize(ceiling, None, fx=size, fy=size)
        lower = cv2.resize(chair, None, fx=size, fy=size)
        _, ceiling_score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(
            gray[:140, 110:380], upper, cv2.TM_CCOEFF_NORMED))
        if ceiling_score < .76:
            continue
        # Find the lower landmark in its physical position relative to the ceiling.
        left = max(0, round(110+x-8*size)-15)
        top = max(0, round(y+89*size)-14)
        area = gray[top:top+lower.shape[0]+28, left:left+lower.shape[1]+30]
        chair_score = cv2.minMaxLoc(cv2.matchTemplate(area, lower, cv2.TM_CCOEFF_NORMED))[1]
        if chair_score >= .63 and chair_score + ceiling_score >= 1.46:
            return True
    return False


@lru_cache(maxsize=1)
def force_open_pattern():
    return cv2.imread(str(ROOT.parent.parent / "assets/heist_force_open.png"), cv2.IMREAD_GRAYSCALE)


def force_open(pixels):
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(gray, force_open_pattern(), cv2.TM_CCOEFF_NORMED))[1] >= .79


@lru_cache(maxsize=1)
def security_passage_panels():
    panel = cv2.imread(str(ROOT / "open_security_passage.png"))
    return [cv2.resize(panel, None, fx=s, fy=s) for s in (.85, .92, 1., 1.08, 1.16)]


def security_passage_open(pixels):
    # The blue panels behind the second grille have uninterrupted gold trim
    # only after the lattice has folded aside. An interrupted pick leaves the
    # diagonal bars across them.
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    region = scene[:160, 32:448]
    if any(cv2.minMaxLoc(cv2.matchTemplate(region, panel, cv2.TM_CCOEFF_NORMED))[1] >= .86
           for panel in security_passage_panels()):
        return True
    # A stunned umbrella guard can hide the full gold pattern. An open grille
    # still reveals long blue panels beside it. Closed lattice bars divide
    # these into short pieces, even where the opening is brightly lit.
    b, g, r = cv2.split(scene[45:167, 175:320].astype(np.int16))
    blue = ((b > 60) & (b - r > 18) & (b - g > 12)).astype(np.uint8)
    vertical = cv2.morphologyEx(blue, cv2.MORPH_OPEN, np.ones((46, 3), np.uint8))
    return any(h >= 65 and 5 <= w <= .32 * h and area >= .55 * w * h
               for _, _, w, h, area in cv2.connectedComponentsWithStats(vertical)[2][1:])


def framed_security_gate_center(pixels):
    """Locate the copper lintel above blue glass while still outside the open gate."""
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene[:152, 32:446].astype(np.int16))
    blue = (b > 76) & (b-r > 30) & (b-g > 22)
    copper = (r > b-3) & (r > 42) & (g > 20)
    above = cv2.boxFilter(copper.astype(np.float32), -1, (1, 7))
    below = cv2.boxFilter(blue.astype(np.float32), -1, (1, 9))
    edge = ((above[8:117] > .65) & (below[18:127] > .65)).astype(np.uint8)
    edge = cv2.morphologyEx(edge, cv2.MORPH_CLOSE, np.ones((3, 12), np.uint8))
    lintels = [(width, float(32+x+width/2)/480)
               for x, _, width, height, area in cv2.connectedComponentsWithStats(edge)[2][1:]
               if 23 <= width <= 168 and 2 <= height <= 19 and height < width*.35
               and area >= width*height*.40]
    return max(lintels)[1] if lintels else None


@lru_cache(maxsize=1)
def office_desk_phones():
    phone = cv2.imread(str(ROOT / "office_entry_phone.png"), cv2.IMREAD_GRAYSCALE)
    return [cv2.resize(phone, None, fx=scale, fy=scale) for scale in (.85, 1., 1.12)]


def at_office_entry_chair(pixels):
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    desk = cv2.cvtColor(scene[295:437, 520:890], cv2.COLOR_BGR2GRAY)
    return any(cv2.minMaxLoc(cv2.matchTemplate(desk, phone, cv2.TM_CCOEFF_NORMED))[1] >= .84
               for phone in office_desk_phones())


@lru_cache(maxsize=1)
def office_door_label():
    return cv2.imread(str(ROOT / "office_side_door_label.png"), cv2.IMREAD_GRAYSCALE)


def office_side_door_prompt(tile):
    gray = cv2.cvtColor(cv2.resize(tile, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(gray, office_door_label(), cv2.TM_CCOEFF_NORMED))[1] >= .83


@lru_cache(maxsize=1)
def reception_patterns():
    return [cv2.imread(str(ROOT / f"reception_{name}.png"), cv2.IMREAD_GRAYSCALE)
            for name in ("seal", "chair")]


@lru_cache(maxsize=1)
def reception_entry_corners():
    corner = cv2.imread(str(ROOT / "reception_entry_corner.png"))
    return [(cv2.resize(corner, None, fx=scale, fy=scale), 94 * scale)
            for scale in (.82, .86, .92, 1., 1.07)]


def at_first_door_right_jamb(pixels):
    # A guard can displace the burrow to the right over the foyer's blue
    # marble. From there the pink lintel and its open grille are on the left.
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene[213:243, 60:242].astype(np.int16))
    if np.mean((b > r + 5) & (b > g + 3) & (g > 21)) < .40:
        return False
    for corner, to_center in reception_entry_corners():
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(scene[:90, :210], corner,
                                                              cv2.TM_CCOEFF_NORMED))
        if score >= .76 and 90 < x + to_center < 202:
            return True
    return False


@lru_cache(maxsize=1)
def reception_computer_patterns():
    assets = ROOT.parent.parent / "assets"
    return [cv2.imread(str(assets / f"heist_lobby_desk_{name}.png"), cv2.IMREAD_GRAYSCALE)
            for name in ("keyboard", "arch")]


@lru_cache(maxsize=1)
def reception_aisle_patterns():
    return [[cv2.imread(str(ROOT / f"reception_{angle}_{name}.png"), cv2.IMREAD_GRAYSCALE)
             for name in ("chair", "medallion")] for angle in ("side", "front")]


def at_reception_desk(pixels):
    game = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(game, cv2.COLOR_BGR2GRAY)
    areas = (gray[115:255, 390:590], gray[245:415, 315:480])
    seal, chair = reception_patterns()
    if cv2.minMaxLoc(cv2.matchTemplate(areas[0], seal, cv2.TM_CCOEFF_NORMED))[1] >= .84:
        # When the burrow catches the front edge, its chair back is smaller
        # while the medallion at the far end is still the same size.
        for scale, threshold in ((1., .80), (.70, .72)):
            back = chair if scale == 1. else cv2.resize(chair, None, fx=scale, fy=scale)
            if cv2.minMaxLoc(cv2.matchTemplate(areas[1], back, cv2.TM_CCOEFF_NORMED))[1] >= threshold:
                return True
    # Approaching from the keyboard side hides the chair behind the counter.
    small = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360))
    keyboard, arch = reception_computer_patterns()
    if (cv2.minMaxLoc(cv2.matchTemplate(small[170:315, 70:635], keyboard,
                                       cv2.TM_CCOEFF_NORMED))[1] >= .73
            and cv2.minMaxLoc(cv2.matchTemplate(small[40:130, 230:435], arch,
                                               cv2.TM_CCOEFF_NORMED))[1] >= .85):
        return True
    # At the left end of the counter the guards can obscure the far door.
    # The angled chair then appears with the seal on the right-hand wall.
    aisle = cv2.cvtColor(cv2.resize(pixels, (640, 360), interpolation=cv2.INTER_AREA),
                         cv2.COLOR_BGR2GRAY)
    areas = ((aisle[125:305, 130:395], aisle[15:172, 405:555]),
             (aisle[126:292, 130:400], aisle[65:183, 235:415]))
    for regions, patterns, thresholds in zip(areas, reception_aisle_patterns(),
                                             ((.82, .82), (.77, .88))):
        if all(cv2.minMaxLoc(cv2.matchTemplate(area, pattern, cv2.TM_CCOEFF_NORMED))[1] >= threshold
               for area, pattern, threshold in zip(regions, patterns, thresholds)):
            return True
    return False


def enemy_bar(pixels, min_width):
    height, width = pixels.shape[:2]
    area = pixels[:round(height * .8944), round(width * .0984):round(width * .8961)]
    saturated = cv2.inRange(cv2.cvtColor(area, cv2.COLOR_BGR2HSV), (0, 190, 175), (179, 255, 255))
    red = cv2.inRange(area, (20, 20, 210), (100, 80, 255)) & saturated
    count, _, stats, _ = cv2.connectedComponentsWithStats(red)
    return any(width * min_width / 2560 <= w <= width * 200 / 2560
               and height * 4 / 1440 <= h <= height * 12 / 1440 and size >= w * h * .65
               for _, _, w, h, size in stats[1:count])


def nearest_teleport(pixels):
    screen = reference_frame(pixels)[100:850, 175:1725]
    candidates = []
    for name in ("map_big_teleport", "map_small_teleport"):
        pattern = templates()[name]
        scores = cv2.matchTemplate(screen, pattern, cv2.TM_CCOEFF_NORMED)
        peaks = (scores == cv2.dilate(scores, np.ones((9, 9), np.uint8))) & (scores >= .81)
        for y, x in zip(*np.where(peaks)):
            center = (x + 175 + pattern.shape[1] / 2, y + 100 + pattern.shape[0] / 2)
            candidates.append(center)
    if candidates:
        x, y = min(candidates, key=lambda point: np.hypot(point[0] - 960, point[1] - 540))
        return x / 1920, y / 1080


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
def security_grille_templates():
    # Offsets are from each visible lattice corner to the middle of the door.
    # At the potted plant the left edge of the gate can be outside the camera.
    variants = []
    for name, offset in (("left", 93), ("inner", 97), ("right", -41), ("side", -61)):
        corner = cv2.imread(str(ROOT / f"security_grille_{name}.png"), cv2.IMREAD_GRAYSCALE)
        for scale in (.85, .93, 1., 1.08, 1.17):
            variants.append((cv2.resize(corner, None, fx=scale, fy=scale), offset * scale,
                             name in {"right", "side"}))
    return variants


@lru_cache(maxsize=1)
def close_grille_templates():
    corner = cv2.imread(str(ROOT / "security_grille_plant_close.png"), cv2.IMREAD_GRAYSCALE)
    return [(scale, cv2.resize(corner, None, fx=scale, fy=scale)) for scale in (.8, .95, 1., 1.08)]


def security_gate_offset(pixels):
    """Signed second-gate centre on the red carpet, in units of half the view width."""
    scene = cv2.resize(pixels, (640, 360), interpolation=cv2.INTER_AREA)
    blue, green, red = cv2.split(scene[287:346, 74:545].astype(np.int16))
    carpet = (red > 45) & (red * 10 > green * 14) & (red * 10 > blue * 13)
    coverage = carpet.mean()
    if coverage < .08:
        return None
    gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    # At the plant beyond the right end of the reception desk only the
    # bottom-right lattice corner and its jamb remain at the far left.
    for scale, corner in close_grille_templates():
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(gray[110:285, :180], corner,
                                                              cv2.TM_CCOEFF_NORMED))
        if score >= .83:
            return max(-1., (x - 55 * scale - 320) / 320)
    if coverage < .18:
        return None
    upper = gray[:230]
    matches = []
    for corner, offset, from_plant in security_grille_templates():
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(upper, corner, cv2.TM_CCOEFF_NORMED))
        center = x + offset
        # Only the view from the plant has an opaque wall behind the grille.
        # Its right jamb can resemble the first, open door's trim from the front.
        if score >= (.84 if from_plant else .80) and (not from_plant or center < 205):
            matches.append((score, center))
    if not matches:
        return None
    _, center = max(matches)
    return min(1., max(-1., (center - 320) / 320))
