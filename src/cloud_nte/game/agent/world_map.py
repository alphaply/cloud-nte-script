"""Current-frame map hints. No second upload, stored waypoints or game input."""

import math
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.visual import load_template, normalized_text

PIN_CANCEL = (0.365, 0.69)


def map_surface(pixels):
    """Match both zoom controls, including dimmed controls behind the pin editor."""
    h, w = pixels.shape[:2]
    if w < 640 or abs(w / h - 16 / 9) > 0.04:
        return ""
    # Inspect just the left strip. Allow for ~2 px of rounding and JPEG blur.
    strip = cv2.resize(pixels[: round(0.75 * h), : round(0.075 * w)], (144, 810))
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    backgrounds = []
    for cy, plus in ((364, True), (772, False)):
        patch = gray[cy - 13 : cy + 14, 83:110]
        bg = min(patch[y - 1 : y + 2, x - 1 : x + 2].mean() for y in (6, 20) for x in (6, 20))
        if bg < 78 or bg - patch[10:17, 7:20].mean(axis=1).min() < 0.4 * bg:
            return ""
        if plus != (bg - patch[5:9, 10:17].mean(axis=0).min() > 0.35 * bg):
            return ""
        backgrounds.append(bg)
    if min(backgrounds) >= 145:
        return "map"

    # Paired buttons, separated by a dark gutter, under a wide white text area.
    def light(x, y):
        col, row = round(x * w), round(y * h)
        return pixels[row - 3 : row + 4, col - 4 : col + 5].mean()

    if (
        max(backgrounds) < 140
        and light(0.50, 0.69) < 90
        and light(0.36, 0.24) < 98
        and all(light(x, 0.69) > 165 for x in (0.31, 0.41, 0.58, 0.68))
        and all(light(x, 0.62) > 175 for x in (0.26, 0.50, 0.74))
    ):
        return "pin"
    return ""


def is_new_pin(vision, pixels):
    """Read just the title before cancelling. Existing pins can look very similar."""
    h, w = pixels.shape[:2]
    title = pixels[round(h * 0.205) : round(h * 0.262), round(w * 0.404) : round(w * 0.596)]
    label, score = vision.text_line(title)
    return score >= 0.8 and normalized_text(label).startswith("创建图钉")


@lru_cache(maxsize=2)
def _icon(name):
    return load_template(Path(__file__).resolve().parents[1] / "assets" / f"{name}.png", optional=True)


def _stations(image):
    """Search small red-ring candidates, not the entire map at every scale."""
    small = cv2.resize(image, (960, 540), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(small.astype(np.int16))
    red = ((r > 99) & (r - g > 26) & (r - b > 22)).astype(np.uint8)
    rings = cv2.dilate(red, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(rings, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    stations = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (14 <= w <= 30 and 14 <= h <= 30):
            continue
        cx, cy = x * 2 + w, y * 2 + h
        if not (130 < cx < 1800 and 70 < cy < 985):
            continue
        patch = image[cy - 30 : cy + 30, cx - 30 : cx + 30]
        for name, title in (("overworld_phone_icon", "电话亭"), ("map_tower", "塔")):
            icon = _icon(name)
            if icon is None:
                continue
            result = cv2.matchTemplate(patch, icon, cv2.TM_CCOEFF_NORMED)
            _, score, _, (i, j) = cv2.minMaxLoc(result)
            if score >= 0.84:
                sx = (cx - 30 + i + icon.shape[1] / 2) / 1920
                sy = (cy - 30 + j + icon.shape[0] / 2) / 1080
                stations.append([title, round(sx, 4), round(sy, 4)])
                break
    return stations


def _target(image):
    # Gold centre, dark gap, gold border. The edge arrow, houses, player
    # triangle and user's coloured pins are not a visible objective centre.
    from .minimap import gold_discs

    points = [
        (x, y) for x, y in gold_discs(image, world_map=True) if 155 < x < 1800 and 80 < y < 980
    ]
    if len(points) == 1:
        x, y = points[0]
        return [round(x / 1920, 4), round(y / 1080, 4)]


def map_hints(pixels, view=None):
    if view is None:
        view = map_surface(pixels)
    if not view:
        return None
    if view == "pin":
        return dict(view="图钉窗口", cancel=list(PIN_CANCEL))
    image = pixels if pixels.shape[:2] == (1080, 1920) else cv2.resize(pixels, (1920, 1080))
    data = dict(view="大地图")
    target = _target(image)
    stations = _stations(image)
    if target:
        data["target"] = target
        stations.sort(key=lambda station: math.dist(target, station[1:]))
        x, y = target
        if not (0.25 <= x <= 0.75 and 0.3 <= y <= 0.7):
            # This client's map can move more than twice the cursor distance.
            # Leave room for inertia and let the player check the next image.
            dx, dy = (0.5 - x) * 0.4, (0.5 - y) * 0.4
            for sx, sy in ((0.5, 0.38), (0.43, 0.55), (0.58, 0.48), (0.37, 0.4), (0.61, 0.62)):
                patch = image[
                    round(sy * 1080) - 24 : round(sy * 1080) + 24,
                    round(sx * 1920) - 24 : round(sx * 1920) + 24,
                ]
                if patch.max() < 120:
                    data["drag"] = dict(
                        start_x=sx, start_y=sy, end_x=round(sx + dx, 3), end_y=round(sy + dy, 3)
                    )
                    break
    if stations:
        data["stations"] = stations[:5]
    return data


def map_shift(before, after):
    """Estimate actual map displacement from agreeing landmarks, ignoring fixed UI."""
    # A swipe with inertia can leave only the bottom of the old frame in
    # view. Mask the stationary controls, keeping roads near all four edges.
    mask = np.full((540, 960), 255, np.uint8)
    mask[:70, :185] = mask[:60, 600:] = 0
    mask[80:425, :80] = 0
    mask[440:, :160] = mask[430:, 795:] = 0
    orb = cv2.ORB_create(nfeatures=1200, fastThreshold=9, edgeThreshold=12)

    def features(image):
        small = cv2.resize(image, (960, 540), interpolation=cv2.INTER_AREA)
        return orb.detectAndCompute(small, mask)

    a, left = features(before)
    b, right = features(after)
    if left is None or right is None or len(right) < 2:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(left, right, k=2)
    # Repeated buildings produce close ties. Count each destination only once.
    best = {}
    for match, runner_up in pairs:
        if match.distance >= 36 or match.distance >= 0.72 * runner_up.distance:
            continue
        prior = best.get(match.trainIdx)
        if prior is None or match.distance < prior.distance:
            best[match.trainIdx] = match
    matches = best.values()
    if len(matches) < 8:
        return None
    points = np.array([a[m.queryIdx].pt for m in matches])
    offsets = np.array([b[m.trainIdx].pt for m in matches]) - points
    delta = np.median(offsets, axis=0)
    good = np.linalg.norm(offsets - delta, axis=1) < 4
    # A single repeated booth or house can yield dozens of false matches.
    if good.sum() < max(8, len(offsets) * 0.55) or np.ptp(points[good], axis=0).max() < 72:
        return None
    dx, dy = np.median(offsets[good], axis=0)
    return round(float(dx) / 960, 3), round(float(dy) / 540, 3)
