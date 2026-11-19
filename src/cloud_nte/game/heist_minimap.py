"""Match the walls in an existing heist minimap frame at stationary waypoints."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

LANDMARKS = ("lg1_elevator", "lg1_stair_arrival", "after_lg1_lasers", "lg2_elevator", "lg2_display_cases")
_Y, _X = np.ogrid[:76, :76]
_RING = (np.hypot(_X-38, _Y-38) > 10) & (np.hypot(_X-38, _Y-38) < 35)


def features(mini):
    gray = cv2.cvtColor(mini, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray -= cv2.GaussianBlur(gray, (0, 0), 2)
    neutral = ((mini.max(axis=2) <= 80) & (np.ptp(mini, axis=2) < 22)).astype(np.uint8)
    mask = (cv2.erode(neutral, np.ones((3, 3), np.uint8)) * _RING).astype(np.float32)
    return mask, gray*mask, gray*gray*mask


@lru_cache(maxsize=1)
def references():
    atlas = cv2.imread(str(Path(__file__).parent / "assets/heist_minimap_landmarks.png"))
    return [features(tile) for tile in np.hsplit(atlas, len(LANDMARKS))]


def locate(pixels):
    height, width = pixels.shape[:2]
    crop = pixels[round(62*height/1080):round(214*height/1080),
                  round(80*width/1920):round(232*width/1920)]
    mini = cv2.resize(crop, (76, 76), interpolation=cv2.INTER_AREA)
    live = [cv2.copyMakeBorder(layer, 6, 6, 6, 6, cv2.BORDER_CONSTANT) for layer in features(mini)]
    mask, value, square = live

    def corr(a, b):
        return cv2.matchTemplate(a, b, cv2.TM_CCORR)

    scores = []
    for name, (other, signal, energy) in zip(LANDMARKS, references()):
        overlap = corr(mask, other)
        count = np.maximum(overlap, 1)
        x, y = corr(value, other), corr(mask, signal)
        variance = np.maximum(0, corr(square, other)-x*x/count) * np.maximum(0, corr(mask, energy)-y*y/count)
        correlation = (corr(value, signal)-x*y/count)/np.sqrt(np.maximum(variance, 1))
        scores.append((float(np.max(np.where(overlap >= 650, correlation, 0))), name))
    scores.sort(reverse=True)
    score, name = scores[0]
    return {"landmark": name if score >= .75 and score-scores[1][0] >= .12 else None,
            "score": round(score, 3)}


def office_floor(pixels):
    scene = cv2.resize(pixels, (320, 180), interpolation=cv2.INTER_AREA)
    blue, green, red = cv2.split(scene[117:159, 82:223].astype(np.int16))
    return ((blue-red > 18) & (blue-green > 7) & (blue > 42)).mean() >= .55
