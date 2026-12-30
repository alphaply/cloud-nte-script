"""Replay only UID-free minimap crops from the December HUD update."""

import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common import minimap as geometry
from cloud_nte.game.common.visual import VisualGame, load_template
from cloud_nte.game.modules.daily.fountain import MINIMAP
from cloud_nte.game.modules.overworld import overworld_field as field
from cloud_nte.game.modules.overworld.overworld_patrol import arrow
from cloud_nte.game.modules.overworld_v2.vision import melee_minimap, minimap_arrow_heading

FIXTURES = Path(__file__).parent / "fixtures"


def rotation_frames():
    # Original stage1_rotation_00..11, kept at 1:1 scale and fixed screen positions.
    strip = load_template(FIXTURES / "minimap_rotation.png")
    for crop in np.vsplit(strip, 12):
        pixels = np.zeros((1080, 1920, 3), np.uint8)
        pixels[81:247, 87:253] = crop
        yield pixels


def test_geometry_preserves_atlas_resolution_and_waypoint_offsets():
    assert geometry.map_legacy_minimap_point(156, 138) == (170, 163.5)
    assert geometry.map_legacy_minimap_point(156 + 113.25, 138) == pytest.approx((293.33, 163.5))
    assert geometry.map_legacy_minimap_bounds(93, 157, 99, 163) == pytest.approx(
        (101.39, 184.19, 107.93, 190.73), abs=0.02
    )
    x, y, w, h = MINIMAP
    assert x * 1920 <= 45 and (x + w) * 1920 >= 296
    assert y * 1080 <= 38 and (y + h) * 1080 >= 289
    assert field.MINIMAP == (87, 81, 166, 166, 76, 76)
    assert geometry.VEHICLE_MINIMAP == (74, 64, 192, 192)
    pixels = next(rotation_frames())
    assert field.minimap(pixels).shape == (76, 76, 3)
    assert geometry.vehicle_minimap_gray(pixels).shape == (176, 176)
    assert melee_minimap(pixels).shape == (170, 170)
    assert geometry.wanted_minimap_pixels() == (154, 279, 252, 321)
    assert geometry.detention_minimap_slice() == (slice(61, 137), slice(68, 224))


def assert_heading(pixels, expected):
    yaw = arrow(pixels, geometry.MINIMAP_ARROW_CENTER)
    assert yaw is not None
    for degrees in (math.degrees(yaw), minimap_arrow_heading(pixels)):
        assert abs((degrees - expected + 180) % 360 - 180) < 4


def test_heading_overworld_arena_and_tower():
    strip = load_template(FIXTURES / "minimap_headings.png")
    for crop, expected in zip(np.vsplit(strip, 3), (330, 0, 90), strict=True):
        pixels = np.zeros((1080, 1920, 3), np.uint8)
        pixels[130:195, 137:202] = crop
        assert_heading(pixels, expected)


async def test_real_camera_pan_keeps_avatar_facing_south_and_tower_stationary():
    progress = [0.0]
    for i, pixels in enumerate(rotation_frames()):
        assert_heading(pixels, 180)
        game = SimpleNamespace(
            frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels, width=1920, height=1080))
        )
        (hit,) = await VisualGame.markers(game, "minimap_tower", MINIMAP)
        assert hit.score >= 0.88
        assert (hit.x * 1920, hit.y * 1080) == pytest.approx((142, 149.5))
        if i == 9:
            assert hit.score == pytest.approx(0.910, abs=0.002)
        mini = field.minimap(pixels)
        if i == 0:
            sweep = field.CameraSweep(mini, 1)
            continue
        assert 0 < sweep.observe(mini) < 25
        assert not sweep.complete and not sweep.stalled
        progress.append(sweep.degrees)
    # This recording is a partial pan. It must never satisfy a full scan.
    assert np.all((np.diff(progress) > 0) & (np.diff(progress) < 25))
    assert 110 < sweep.degrees < 150


@pytest.mark.parametrize("width", [960, 1280, 1600])
async def test_tower_on_downsampled_rotation_09(width):
    pixels = list(rotation_frames())[9]
    height = width * 9 // 16
    resized = cv2.resize(pixels, (width, height), interpolation=cv2.INTER_AREA)
    frame = SimpleNamespace(pixels=resized, width=width, height=height)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame))
    (hit,) = await VisualGame.markers(game, "minimap_tower", MINIMAP)
    assert hit.score >= 0.88
    assert (hit.x * 1920, hit.y * 1080) == pytest.approx((142, 149.5), abs=1)


@pytest.mark.parametrize(
    "centers,top,expected",
    [([152], 139, 1), ([128], 152, 1), ([120], 156, 1), ([100], 139, 0), ([152, 206], 139, 0)],
)
@pytest.mark.parametrize("width", [1280, 1920, 2560])
async def test_cafe_tower_fragment_requires_unique_position_by_player(centers, top, expected, width):
    # The player arrow covers the right of the tower leaving only 17 of 36 columns.
    icon = load_template(Path("src/cloud_nte/game/assets/minimap_tower.png"))
    icon = cv2.resize(icon, (36, 37))
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for x in centers:
        pixels[top:top + 37, x - 18 : x - 1] = icon[:, :17]
    height = width * 9 // 16
    resized = cv2.resize(pixels, (width, height), interpolation=cv2.INTER_AREA)
    frame = SimpleNamespace(pixels=resized, width=width, height=height)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame))
    hits = await VisualGame.markers(game, "minimap_tower", MINIMAP)
    assert len(hits) == expected
    if expected:
        assert (hits[0].x * 1920, hits[0].y * 1080) == pytest.approx(
            (centers[0], top + 18.5), abs=1
        )


@pytest.mark.parametrize("direction", [-1, 1])
def test_full_rotation_requires_measured_return_to_start(direction):
    # Render an entire revolution on the updated HUD with a stationary background.
    y, x = np.ogrid[:300, :300]
    bearing = np.degrees(np.arctan2(x - 170, 160 - y))
    radius = np.hypot(x - 170, y - 160)
    for angle in range(0, 361, 30):
        pixels = np.full((300, 300, 3), 22, np.uint8)
        sector = abs((bearing - direction * angle + 180) % 360 - 180) < 38
        pixels[sector & (radius >= 20) & (radius <= 48)] = 75
        mini = field.minimap(pixels)
        if not angle:
            sweep = field.CameraSweep(mini, direction)
        else:
            sweep.observe(mini)
        assert sweep.complete == (angle == 360)
    assert sweep.degrees == pytest.approx(360, abs=2)
