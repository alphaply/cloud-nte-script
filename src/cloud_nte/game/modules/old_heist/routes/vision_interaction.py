"""Recognize a selected pickup while walking through a recorded observation segment."""

from functools import lru_cache

import cv2
import numpy as np

from cloud_nte.game.modules.old_heist.routes import vision


@lru_cache
def keycaps():
    image = cv2.imread(str(vision.ROOT / "interaction_f_keycaps.png"), cv2.IMREAD_GRAYSCALE)
    return np.vsplit(image, 2)


def selected_interaction(tile):
    # All selectable rows align to the same column. The icon itself varies
    # between money, files and other loot, so use only the outer pink rim.
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    pattern = cv2.cvtColor(vision.templates()["interactable"], cv2.COLOR_BGR2GRAY)
    mask = vision.interaction_mask()
    scores = cv2.matchTemplate(gray[:, 46:110], pattern, cv2.TM_CCOEFF_NORMED, mask=mask)
    np.nan_to_num(scores, copy=False, nan=-1, posinf=-1, neginf=-1)
    for _ in range(3):
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .56:
            return None
        x += 46
        height, width = pattern.shape
        rim = tile[y:y + height, x:x + width][mask > 0].astype(np.int16)
        pink = (rim[:, 2] > rim[:, 1] + 9) & (rim[:, 0] > rim[:, 1] + 6)
        cap = gray[y + 11:y + 36, 11:36]
        if pink.mean() > .45 and any(cv2.minMaxLoc(cv2.matchTemplate(
                cap, keycap, cv2.TM_CCOEFF_NORMED))[1] >= .72 for keycap in keycaps()):
            return x + width / 2, y + height / 2
        scores[max(0, y - 16):y + 17] = -1
    return None
