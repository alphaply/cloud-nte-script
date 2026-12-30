"""The named cafe's partly occluded tower still requires unique shape and panel text."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.city import city
from cloud_nte.runtime.browser import TaskError

REGION = (0.43, 0.46, 0.065, 0.085)
FIXTURES = Path(__file__).parent / "fixtures/owner_route"


def reader(crop, size=(1920, 1080)):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[480:600, 810:970] = crop
    if size != (1920, 1080):
        pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    frame = SimpleNamespace(pixels=pixels, width=size[0], height=size[1])
    return SimpleNamespace(frame=AsyncMock(return_value=frame))


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
@pytest.mark.parametrize(
    "name,present", [("occluded", True), ("normal", True), ("background", False)]
)
async def test_actual_tower_cap_and_background_at_both_resolutions(size, name, present):
    game = reader(load_template(FIXTURES / f"tower_{name}.png"), size)
    hits = await VisualGame.markers(game, "map_tower_cap", REGION)
    assert len(hits) == int(present)
    if present:
        assert hits[0].score >= 0.95
        assert abs(hits[0].x * 1920 - 898) <= 2
        assert abs(hits[0].y * 1080 - 538) <= 2
    if name == "occluded":
        assert await VisualGame.markers(game, "map_tower", REGION) == []


async def test_same_shape_without_red_ring_is_rejected():
    crop = load_template(FIXTURES / "tower_occluded.png")
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    assert (
        await VisualGame.markers(
            reader(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)), "map_tower_cap", REGION
        )
        == []
    )


async def test_two_distinct_tower_caps_are_ambiguous():
    cap = load_template(Path(city.__file__).resolve().parents[2] / "assets/map_tower_cap.png")
    crop = np.zeros((120, 160, 3), np.uint8)
    crop[25:43, 25:65] = cap
    crop[65:83, 90:130] = cap
    assert await VisualGame.markers(reader(crop), "map_tower_cap", REGION) == []


@pytest.mark.parametrize("full_count", [0, 1, 2])
async def test_cap_only_follows_named_shop_and_missing_full_marker(monkeypatch, full_count):
    monkeypatch.setattr(city, "open_city", AsyncMock())
    events = []
    hit = TextHit("map_tower_cap", 0.98, 898 / 1920, 538 / 1080, 40 / 1920, 18 / 1080)

    async def confirm(game):
        events.append("confirmed_tower_name")

    async def wait_text(text, *args, **kwargs):
        events.append(text)

    async def markers(name, region, **kwargs):
        assert "一咖舍" in events and "卷叶榕大道店" in events
        assert region == REGION
        return [hit] * full_count if name == "map_tower" else [hit]

    async def click_text(text, *args, **kwargs):
        if text == "传送":
            assert events[-1] == "confirmed_tower_name"
            events.append("teleport")

    monkeypatch.setattr(city, "confirm_owner_tower", confirm)
    game = SimpleNamespace(
        tap=AsyncMock(),
        scroll=AsyncMock(),
        wait_text=wait_text,
        markers=AsyncMock(side_effect=markers),
        click_text=click_text,
        wait_map=AsyncMock(),
    )
    if full_count == 2:
        with pytest.raises(TaskError) as error:
            await city.teleport_owner_tower(game)
        assert error.value.code == "owner_teleport_missing"
        assert "teleport" not in events
    else:
        await city.teleport_owner_tower(game)
        assert events[-1] == "teleport"
    assert [call.args[0] for call in game.markers.await_args_list] == (
        ["map_tower", "map_tower_cap"] if full_count == 0 else ["map_tower"]
    )


async def test_missing_tower_name_never_submits_teleport(monkeypatch):
    monkeypatch.setattr(city, "open_city", AsyncMock())
    monkeypatch.setattr(
        city,
        "confirm_owner_tower",
        AsyncMock(side_effect=TaskError("owner_teleport_unconfirmed", "未确认塔名")),
    )
    hit = TextHit("map_tower_cap", 0.98, 0.47, 0.5, 0.02, 0.02)
    game = SimpleNamespace(
        tap=AsyncMock(),
        scroll=AsyncMock(),
        wait_text=AsyncMock(),
        markers=AsyncMock(side_effect=[[], [hit]]),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
    )
    with pytest.raises(TaskError) as error:
        await city.teleport_owner_tower(game)
    assert error.value.code == "owner_teleport_unconfirmed"
    assert all(call.args[0] != "传送" for call in game.click_text.await_args_list)
    game.wait_map.assert_not_awaited()
