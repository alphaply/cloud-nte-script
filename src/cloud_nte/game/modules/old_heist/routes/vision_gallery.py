"""Read the gallery's exit messages, patrol light and enemy indicators."""

from functools import lru_cache

import cv2
import numpy as np

from cloud_nte.game.modules.old_heist.routes.vision import ROOT

REGIONS = {
    "gallery_exit_message": (774, 498, 370, 84),
    "gallery_aisle": (844, 368, 464, 204, 116, 51),
    "gallery_counter_lane": (320, 390, 1600, 210, 400, 53),
    "gallery_knight_floor": (524, 584, 588, 260, 147, 65),
    "gallery_register_floor": (1220, 640, 520, 250, 130, 62),
    "gallery_side_wall": (1334, 224, 358, 456, 90, 114),
    "gallery_archive_door": (1256, 184, 484, 832, 121, 208),
}
ENEMY_REGION = (160, 24, 1540, 640, 770, 320)
# Minimap pixels on the vault plan. The entry walk follows this column from
# the transverse gallery into the aisle between the two rows of exhibits.
VAULT_AISLE_X = 76
VAULT_LASER_EXIT_Y = 158
VAULT_JUNCTION_Y = 237


@lru_cache
def pattern(name):
    return cv2.imread(str(ROOT / f"{name}.png"), cv2.IMREAD_GRAYSCALE)


def label_visible(tile, name, threshold):
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(gray, pattern(name), cv2.TM_CCOEFF_NORMED))[1] >= threshold


def patrol_light(tile):
    # The carpet and Mint's hat are permanently red. The scanner sweeps the
    # aisle on the right at the first exit, above the carpet.
    aisle = tile[:, 53:111]
    b, g, r = cv2.split(aisle.astype(np.int16))
    red = (r > 55) & (r - g > 20) & (r - b > 13)
    glow = (r > 32) & (r - g > 12) & (r - b > 8)
    if np.count_nonzero(red) > 400:
        return "near"
    if (np.count_nonzero(red) < 75 and np.count_nonzero(glow) < 170
            and aisle.std() > 4 and 7 < np.median(aisle) < 70):
        return "clear"
    return "unknown"


def side_patrol_light(tile):
    b, g, r = cv2.split(tile.astype(np.int16))
    glow = np.mean((r > g + 14) & (r > b + 3) & (r > 40))
    # From the deeper side of the niche only the reflected sweep reaches
    # the wall. Even at its peak, its red channel can stay below 30.
    reflection = np.mean((r >= 20) & (r >= g + 7) & (r >= b))
    if glow > .45 or reflection > .57:
        return "near"
    if glow < .07 and reflection < .12 and 6 < np.median(tile) < 65:
        return "clear"
    return "unknown"


def knight_patrol_light(tile):
    # After the double jump, a second drone can project a disc across the
    # aisle in front of the knight. The cube reflection is below this crop.
    b, g, r = cv2.split(tile.astype(np.int16))
    red = (r > 54) & (r > g + 30) & (r > b + 11) & (b >= g - 2)
    # The left-hand drone can remain over the stairs while the one on the
    # right has cleared Mint's forward lane between the knight and counter.
    rows = red[:, 78:136].sum(axis=1)
    if (rows >= 13).sum() >= 4:
        return "near"
    if rows.max() < 8 and tile.std() > 5:
        return "clear"
    return "unknown"


def register_patrol_light(tile):
    # The second scanner sweeps the floor beyond the till, from the right.
    b, g, r = cv2.split(tile.astype(np.int16))
    pink = (r > 55) & (r > g + 23) & (r > b + 8) & (b >= g - 5)
    floor = pink[17:, 20:120].mean()
    if floor > .23:
        return "near"
    if floor < .07 and tile.std() > 5:
        return "clear"
    return "unknown"


def archive_patrol_light(tile):
    # From the entrance the drone flies over the right-hand shelving lane.
    # The disc leaves the foreground before the last red light leaves the wall.
    b, g, r = cv2.split(tile.astype(np.int16))
    glow = (r > 44) & (r > g + 17) & (r > b + 9) & (b > g)
    disc = (r > 70) & (r > g + 39) & (r > b + 29)
    wall = glow[14:124, :112].mean()
    far_right = glow[:100, 84:].mean()
    floor = disc[124:207, 6:119].mean()
    if wall > .30 or floor > .10:
        return "near"
    if wall < .05 and far_right < .085 and floor < .018 and tile.std() > 6:
        return "clear"
    return "unknown"


def central_carpet_right_edge(pixels):
    """Locate the right edge of the patterned stair carpet from the cross aisle."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene[344:366].astype(np.int16))
    red = (r > 43) & (r > g + 16) & (r > b + 4)
    # The weave produces dark lines across the red carpet. A scanner lighting
    # the smooth stone alongside it does not have this texture.
    coverage = red.reshape(22, 60, 16).mean(axis=(0, 2))
    texture = np.abs(np.diff(r, axis=0)).reshape(21, 60, 16).mean(axis=(0, 2))
    blocks = ((coverage > .50) & (texture > 6)).astype(np.uint8)[None, :]
    blocks = cv2.morphologyEx(blocks, cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8))
    spans = [(w, x) for x, _, w, _, _ in cv2.connectedComponentsWithStats(blocks)[2][1:] if w >= 4]
    if not spans:
        return None
    width, left = max(spans)
    # From the left display counter only the near edge is on screen. The
    # carpet is 26–27 blocks wide here; remeasure after the first movement.
    right = left + (27 if left + width == 60 else width)
    return float(right / 60)


def counter_patrol_light(tile):
    def red_cone(region):
        b, g, r = cv2.split(region.astype(np.int16))
        return np.mean((r > 43) & (r > g + 17) & (r > b + 7) & (b > g + 1))

    # At the right edge of the striped carpet the reference runner waits
    # for the beam on the stairs' left. A beam disappearing behind the
    # rightmost party portraits is still sweeping the counter aisle.
    left = red_cone(tile[6:52, :78])
    right = red_cone(tile[:50, 235:356])
    far_right = red_cone(tile[6:50, 383:])
    if left >= .19 and right < .075 and far_right < .13:
        return "clear"
    if right > .13 or far_right > .25:
        return "near"
    return "unknown"


def alcove_center(pixels):
    """Locate the recess itself, from its lintel, pedestal or lower sill."""
    scene = cv2.cvtColor(cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    # Both wall lamps are identical. From the wrong side of the niche a
    # single lamp projects a plausible center onto a panel of solid wall.
    for name, top, bottom, scales, offset, mirror in (
        ("gallery_alcove_lintel", 0, 208, (.65, .75, .85, .95, 1., 1.1, 1.2, 1.35), .5, False),
        ("gallery_alcove_pedestal", 125, 440, (.55, .65, .75, .85, .95, 1., 1.08), .5, False),
        ("gallery_alcove_side_pedestal", 120, 430, (.75, .87, 1., 1.14, 1.32, 1.48), .5, True),
        # The sill remains visible beside Mint even when the lintel is above
        # the screen. Its center is 139 pixels from the left edge of this crop.
        ("gallery_alcove_sill", 215, 444, (.54, .65, .76, .87, 1., 1.14, 1.25), 139/116, True),
    ):
        template = pattern(name)
        views = [(template, offset)]
        if mirror:
            views.append((cv2.flip(template, 1), 1 - offset))
        best, center = .73, None
        for view, fraction in views:
            for scale in scales:
                needle = cv2.resize(view, None, fx=scale, fy=scale)
                scores = cv2.matchTemplate(scene[top:bottom, 12:948], needle, cv2.TM_CCOEFF_NORMED)
                _, score, _, (x, _) = cv2.minMaxLoc(scores)
                if score > best:
                    best, center = score, (12 + x + needle.shape[1] * fraction) / 960
        if center is not None:
            return center
    return None


def at_central_gallery_stairs(pixels):
    """The diamond marble border runs under Mint and faces the red exhibit on the stairs."""
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA).astype(np.int16)
    b, g, r = cv2.split(scene)
    crystal = (r > 88) & (r > g + 28) & (r > b + 17)
    if crystal[44:105, 155:307].mean() < .065:
        return False
    marble = (b > 105) & (g > 95) & (r > 75) & (b >= r + 4) & (g > r - 5) & (np.ptp(scene, axis=2) < 69)
    return sum(marble[y:y + 5, 165:320].sum() >= 17 for y in (203, 216, 228, 240)) >= 3


def outside_gallery_alcove(pixels):
    # After the forward step the wide runner carpet disappears beneath the
    # camera. If it still spans both sides, Mint stopped against the outer wall.
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene[230:250].astype(np.int16))
    red = (r > 22) & (r > g + 9) & (r > b + 3)
    return red[:, 55:175].mean() > .18 and red[:, 289:413].mean() > .28


def laser_corridor(pixels):
    """Locate the intersecting red beams and stained glass above the carpet aisle."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene.astype(np.int16))
    red = ((r > 199) & (r - b > 74) & (r - g > 70)).astype(np.uint8)
    lines = cv2.HoughLinesP(red[65:450, 70:875], 1, np.pi / 180, 49, minLineLength=110, maxLineGap=16)
    ascending = descending = 0
    for (x1, y1, x2, y2), in (() if lines is None else lines):
        dx, dy = x2 - x1, y2 - y1
        if abs(dx) > 25 and .11 * abs(dx) < abs(dy) < 4 * abs(dx):
            if dx * dy > 0:
                ascending += 1
            else:
                descending += 1
    beams = ascending >= 3 and descending >= 3

    cyan = (b > 105) & (b - r >= 18) & (b - g >= -20) & (g >= 75) & (g - r >= -5)
    window = cyan[45:260, 160:830].astype(np.uint8)
    window = cv2.morphologyEx(window, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    candidates = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(window)[2][1:]:
        if not (21 <= w <= 230 and .45 * w <= h <= 2.5 * w and area > .27 * w * h):
            continue
        x, y = x + 160, y + 45
        if abs(y - max(45, 276 - 1.4 * w)) > 34:
            continue
        if scene[y:y+h, x:x+w].std(axis=(0, 1)).mean() >= 34:
            candidates.append((int(area), (x + w / 2) / 960, float(w) / 960))
    if not candidates:
        return beams, None
    _, center, width = max(candidates)
    return beams, (center, width)


def first_exit_railing(pixels):
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    return label_visible(scene[130:254, 70:440], "first_exit_railing", .84)


def vault_minimap_position(pixels):
    """Match the visible minimap walls, masking the player, HUD and unmapped cells."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    tile = scene[32:107, 41:116]
    yy, xx = np.ogrid[-37:38, -37:38]
    visible = ((xx**2 + yy**2 < 45**2) & ((xx/10)**2 + ((yy-1)/12)**2 > 1)
               & ((xx-48)**2 + (yy+15)**2 > 17**2) & (tile.max(axis=2) < 85))
    if visible.sum() < 2400:
        return None
    mask = visible.astype(np.float32)
    radar = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY).astype(np.float32)
    plan = pattern("vault_minimap")
    known = (plan != 255).astype(np.float32)
    walls = plan.astype(np.float32) * known

    def correlate(area, kernel):
        return cv2.matchTemplate(area, kernel, cv2.TM_CCORR)

    # Normalized correlation over the intersection of both valid regions.
    count = np.maximum(1, correlate(known, mask))
    wall_sum = correlate(walls, mask)
    radar_sum = correlate(known, radar * mask)
    wall_variance = np.maximum(0, correlate(walls**2, mask) - wall_sum**2 / count)
    radar_variance = np.maximum(0, correlate(known, radar**2 * mask) - radar_sum**2 / count)
    covariance = correlate(walls, radar * mask) - wall_sum * radar_sum / count
    scores = covariance / np.sqrt(np.maximum(1, wall_variance * radar_variance))
    scores[(count < .78 * mask.sum()) | (radar_variance / count < 25)] = -1
    _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    if peak < .72:
        return None
    scores[max(0, y-6):y+7, max(0, x-6):x+7] = -1
    if peak - scores.max() < .09:
        return None
    return x + 37, y + 37


def enemy_markers(tile):
    """Count distinct pink skull indicators, excluding the minimap and party."""
    icon = pattern("gallery_guard_marker")
    h, w = icon.shape
    scores = cv2.matchTemplate(cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY), icon, cv2.TM_CCOEFF_NORMED)
    points = []
    for _ in range(8):
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .73:
            break
        b, g, r = cv2.split(tile[y:y+h, x:x+w].astype(np.int16))
        outside_minimap = x + w // 2 > 65 or y + h // 2 > 112
        if outside_minimap and np.count_nonzero((r > 150) & (r - g > 15) & (r - b > 7) & (g > 95)) >= 55:
            points.append((x + w // 2, y + h // 2))
        scores[max(0, y-h):y+h+1, max(0, x-w):x+w+1] = -1
    return points
