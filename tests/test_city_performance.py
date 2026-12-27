from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.city.city_performance import (
    business_stars,
    estimate_700,
    settlement_stars,
)


@pytest.mark.parametrize("height", [720, 1080, 1440])
@pytest.mark.parametrize("stars, count", [
    ((0, 0, 0), 0), ((1, 0, 0), 1), ((1, 1, 0), 2), ((1, 1, 1), 3), ((1, 0, 1), None),
])
def test_business_star_samples_at_native_resolution(height, stars, count):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for y, gold in zip((185, 249, 312), stars):
        pixels[y - 8:y + 8, 1820:1836] = (60, 210, 255) if gold else (150, 150, 150)
    frame = SimpleNamespace(pixels=cv2.resize(pixels, (height * 16 // 9, height)))
    assert business_stars(frame) == count
    frame.pixels[:height // 5] = 0
    assert business_stars(frame) is None


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_all_three_settlement_positions_are_required(count):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    gold = cv2.cvtColor(np.array([[[25, 220, 255]]], np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    for index, x in enumerate((910, 960, 1010)):
        pixels[287:303, x - 8 : x + 8] = gold if index < count else (150, 150, 150)
    assert settlement_stars(SimpleNamespace(pixels=pixels)) == count
    pixels[287:303, 1002:1018] = 0
    assert settlement_stars(SimpleNamespace(pixels=pixels)) is None


def test_zero_vitality_estimate_discloses_assumed_cost_and_full_cycle():
    receipt = dict(stars=3, cost=0, zero_vitality_probe=True, cycle_seconds=30)
    estimate = estimate_700([receipt])
    assert estimate["rounds"] == 117 and estimate["minutes"] == 58.5
    assert estimate["cost_measured"] is False
    assert estimate_700([{**receipt, "stars": 2}]) is None
    measured = estimate_700([{**receipt, "zero_vitality_probe": False, "cost": 6}])
    assert measured["cost_measured"] is True
