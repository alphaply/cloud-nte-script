from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.visual import VisualGame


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
