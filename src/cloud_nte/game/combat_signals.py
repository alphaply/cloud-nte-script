"""Independent local CV signals; portrait glow is never evidence of a full cycle."""

from dataclasses import replace

import cv2
import numpy as np

_Y, _X = np.mgrid[:50, :50]
_R = np.hypot(_X - 24.5, _Y - 24.5)
_ANGLE = ((np.arctan2(_Y - 24.5, _X - 24.5) + np.pi) / (2 * np.pi) * 36).astype(int) % 36
_RING = (_R > 20) & (_R < 25)
_BINS = [_RING & (_ANGLE == i) for i in range(36)]


def cycle_state(crop):
    if crop.shape[:2] != (50, 50):
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    # The colored element icon confirms that this is the game HUD, not a menu.
    icon = (hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 70)
    if icon[_R < 15].mean() < 0.12:
        return None
    white = (hsv[:, :, 1] < 100) & (hsv[:, :, 2] > 185)
    filled = np.array([white[mask].mean() > 0.35 for mask in _BINS])
    coverage = filled.mean()
    return True if coverage >= 0.94 else False if coverage <= 0.80 else None


def _diamond(contour):
    area = cv2.contourArea(contour)
    x, y, w, h = cv2.boundingRect(contour)
    if not (160 < area < 850 and 18 <= w <= 38 and 18 <= h <= 38):
        return False
    polygon = cv2.approxPolyDP(contour, 0.045 * cv2.arcLength(contour, True), True)
    if len(polygon) != 4 or not cv2.isContourConvex(polygon):
        return False
    cx, cy = x + w / 2, y + h / 2
    if not (20 < cx < 35 and 14 < cy < 29 and 0.4 < area / (w * h) < 0.72):
        return False
    points = polygon[:, 0, :]
    # A square face/hair patch must not pass as a rotated outline badge.
    return all(min(abs(px - cx) / w, abs(py - cy) / h) < 0.20 for px, py in points)


def reaction_badge(crop):
    if crop.shape[:2] != (48, 48):
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    for threshold in (90, 110, 120, 150, 180):
        contours, hierarchy = cv2.findContours(
            (gray > threshold).astype(np.uint8) * 255, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
        )
        if hierarchy is None:
            continue
        for i, outer in enumerate(contours):
            child = hierarchy[0, i, 2]
            if child < 0 or not _diamond(outer):
                continue
            while child >= 0:
                ratio = cv2.contourArea(contours[child]) / cv2.contourArea(outer)
                if _diamond(contours[child]) and 0.50 < ratio < 0.94:
                    return True
                child = hierarchy[0, child, 0]
    return False


def switch_available(crop):
    if crop.shape[:2] != (30, 30):
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white = (hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 175)
    return bool(white[3:26, 4:24].sum() >= 18)


class SignalWatch:
    """Two distinct frames for positive signals, immediate rejection on new negatives."""

    def __init__(self):
        self.last_frame = None
        self.previous = None

    def update(self, tiles, hud):
        raw = (
            cycle_state(tiles.tile("cycle")),
            tuple(reaction_badge(tiles.tile(f"reaction{i}")) for i in range(1, 5)),
        )
        prior = self.previous if tiles.frame_id != self.last_frame else None
        full = raw[0]
        if full is True and (prior is None or prior[0] is not True):
            full = None
        ready = tuple(
            value if value is not True else bool(prior and prior[1][i] is True)
            for i, value in enumerate(raw[1])
        )
        if tiles.frame_id != self.last_frame:
            self.previous, self.last_frame = raw, tiles.frame_id
        return replace(
            hud,
            cycle_full=full,
            reaction_ready=tuple(
                False if i + 1 == hud.active_slot else v for i, v in enumerate(ready)
            ),
            switch_ready=tuple(switch_available(tiles.tile(f"switch{i}")) for i in range(1, 5)),
        )
