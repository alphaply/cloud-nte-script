"""Read the gallery's exit messages, patrol light and enemy indicators."""

from functools import lru_cache

import cv2
import numpy as np

from cloud_nte.game.heist_routes.vision import ROOT

REGIONS = {
    "gallery_exit_message": (774, 498, 370, 84),
    "gallery_aisle": (844, 368, 464, 204, 116, 51),
    "gallery_enemies": (300, 24, 1400, 548, 700, 274),
}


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


def alcove_center(pixels):
    """Locate the pedestal or, when Mint covers it, its right wall lamp."""
    scene = cv2.cvtColor(cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    pedestal = pattern("gallery_alcove_pedestal")
    lamp = pattern("gallery_alcove_lamp")
    best, center = .72, None
    for scale in (.55, .65, .75, .85, .95, 1.0, 1.08):
        needle = cv2.resize(pedestal, None, fx=scale, fy=scale)
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(scene[125:440, 80:880], needle, cv2.TM_CCOEFF_NORMED))
        if score > best:
            best = score
            center = (80 + x + needle.shape[1] / 2) / 960
    if center is not None:
        return center
    for scale in (.55, .65, .75, .85, .92, 1.0, 1.08):
        needle = cv2.resize(lamp, None, fx=scale, fy=scale)
        scores = cv2.matchTemplate(scene[:260, 470:950], needle, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, _) = cv2.minMaxLoc(scores)
        projected = (470 + x + needle.shape[1] / 2 - 300 * scale) / 960
        # The two lamps look alike. Only use the right lamp to center a nearly
        # aligned niche when Mint obscures the pedestal.
        if score > max(best, .75) and .37 < projected < .64:
            best, center = score, projected
    return center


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
        if np.count_nonzero((r > 150) & (r - g > 15) & (r - b > 7) & (g > 95)) >= 55:
            points.append((x + w // 2, y + h // 2))
        scores[max(0, y-h):y+h+1, max(0, x-w):x+w+1] = -1
    return points
