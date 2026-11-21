from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, VisualGame, merge_marker_scales


@pytest.mark.parametrize("kind", ["tower", "phone"])
async def test_resampled_720p_tower_does_not_confuse_round_phone_marker(kind):
    crop = cv2.imread(f"tests/fixtures/map_{kind}_720.png")
    pixels = np.zeros((720, 1280, 3), np.uint8)
    pixels[300 : 300 + crop.shape[0], 400 : 400 + crop.shape[1]] = crop
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels, width=1280, height=720))
    hits = await game.markers("map_tower", (0.08, 0.08, 0.62, 0.87), fresh=True)
    if kind == "tower":
        assert hits and all(hit.score >= 0.88 for hit in hits)
        assert 400 / 1280 < hits[0].x < 451 / 1280
    else:
        assert not hits


async def test_owner_tower_real_frame_returns_one_location_not_three_scales():
    crop = cv2.imread("tests/fixtures/owner_tower_match_region.png")
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[496:589, 825:951] = crop
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels, width=1920, height=1080))
    hits = await game.markers("map_tower", (0.43, 0.46, 0.065, 0.085), fresh=True)
    assert len(hits) == 1
    assert hits[0].score > 0.99
    assert abs(hits[0].x * 1920 - 898) < 1
    assert abs(hits[0].y * 1080 - 549.5) < 1


async def test_two_adjacent_real_tower_shapes_remain_ambiguous():
    template = cv2.imread("src/cloud_nte/game/assets/map_tower.png")
    height, width = template.shape[:2]
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for left in (850, 895):
        pixels[520 : 520 + height, left : left + width] = template
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels, width=1920, height=1080))
    hits = await game.markers("map_tower", (0.4, 0.4, 0.15, 0.2), fresh=True)
    assert len(hits) == 2
    assert abs(abs(hits[0].x - hits[1].x) * 1920 - 45) < 1


def test_scale_nms_keeps_highest_score_without_merging_nearby_overlapping_markers():
    strongest = TextHit("map_tower", 0.99, 0.5, 0.5, 0.02, 0.04)
    duplicate = TextHit("map_tower", 0.92, 0.5005, 0.5, 0.021, 0.042)
    neighbor = TextHit("map_tower", 0.95, 0.505, 0.5, 0.02, 0.04)
    assert merge_marker_scales([duplicate, neighbor, strongest]) == [strongest, neighbor]
