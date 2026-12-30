from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common import visual
from cloud_nte.game.common.visual import TextHit, VisualGame, load_template, merge_marker_scales
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision


@pytest.fixture
def tower_assets(monkeypatch, tmp_path):
    root = tmp_path / "云异环助手" / "game"
    assets = root / "assets"
    assets.mkdir(parents=True)
    monkeypatch.setattr(visual, "__file__", str(root / "common" / "visual.py"))
    return assets


@pytest.mark.parametrize("name", ["map_tower", "map_tower_cap"])
async def test_tower_template_uses_filesystem_bytes_under_unicode_paths(
    tower_assets, monkeypatch, name
):
    data = Path(f"src/cloud_nte/game/assets/{name}.png").read_bytes()
    (tower_assets / f"{name}.png").write_bytes(data)
    # Emulate an OpenCV build whose filename API cannot open this directory.
    monkeypatch.setattr(cv2, "imread", lambda *args: None)
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    crop = Path("tests/fixtures/owner_tower_match_region.png")
    pixels[496:589, 825:951] = Vision.decode(crop.read_bytes())
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels, width=1920, height=1080))
    (hit,) = await game.markers(name, (0.43, 0.46, 0.065, 0.085), fresh=True)
    assert abs(hit.x * 1920 - 898) < 1


@pytest.mark.parametrize("data,code,reason", [
    (None, "resource_missing", "missing"),
    ("directory", "resource_unreadable", "read_failed"),
    (b"", "resource_unreadable", "decode_failed"),
    (b"invalid", "resource_unreadable", "decode_failed"),
])
async def test_tower_file_error_names_only_the_asset(tower_assets, data, code, reason):
    path = tower_assets / "map_tower.png"
    if data == "directory":
        path.mkdir()
    elif data is not None:
        path.write_bytes(data)
    game = object.__new__(VisualGame)
    game.frame = AsyncMock()
    with pytest.raises(TaskError) as caught:
        await game.markers("map_tower", (0.43, 0.46, 0.065, 0.085), fresh=True)
    error = caught.value
    assert error.code == code
    assert error.details == {"resource": "map_tower.png", "reason": reason}
    assert "map_tower.png" in error.message
    assert str(tower_assets) not in str(error.details) + error.message
    assert visual.load_template(path, optional=True) is None


@pytest.mark.parametrize("kind", ["tower", "phone"])
async def test_resampled_720p_tower_does_not_confuse_round_phone_marker(kind):
    crop = load_template(Path(f"tests/fixtures/map_{kind}_720.png"))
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
    crop = load_template(Path("tests/fixtures/owner_tower_match_region.png"))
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
    template = load_template(Path("src/cloud_nte/game/assets/map_tower.png"))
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
