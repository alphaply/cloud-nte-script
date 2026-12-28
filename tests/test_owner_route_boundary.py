"""Replay the tower waypoint at the wall; allow only explicit pixel tolerance."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common import movement
from cloud_nte.game.common.visual import TextHit, VisualGame
from cloud_nte.game.modules.city import city
from cloud_nte.game.modules.daily import fountain
from cloud_nte.runtime.browser import TaskError

BOUNDS = (93, 157, 99, 163)


@pytest.mark.parametrize(
    "x,y,allowed",
    [
        (92, 156, True),
        (100, 164, True),
        (91.9, 162, False),
        (100.1, 162, False),
        (95, 155.9, False),
        (95, 164.1, False),
    ],
)
def test_explicit_tolerance_never_exceeds_one_reference_pixel(x, y, allowed):
    hit = TextHit("minimap_tower", 0.99, x / 1920, y / 1080, 0.01, 0.02)
    assert fountain.in_box(hit, BOUNDS, tolerance=1) is allowed


@pytest.mark.parametrize("tolerance,reached", [(0, False), (1, True)])
async def test_actual_wall_capture_stops_without_another_step_only_with_opt_in(
    monkeypatch,
    tolerance,
    reached,
):
    import cv2
    import numpy as np

    crop = cv2.imread(str(Path(__file__).parent / "fixtures/owner_route/wall_minimap.png"))
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[25:250, 40:260] = crop
    sample = SimpleNamespace(pixels=frame, width=1920, height=1080)
    reader = SimpleNamespace(frame=AsyncMock(return_value=sample))
    hits = await VisualGame.markers(reader, "minimap_tower", fountain.MINIMAP, fresh=True)
    assert len(hits) == 1 and hits[0].score > 0.99
    assert (hits[0].x * 1920, hits[0].y * 1080) == (92.5, 162)
    reader.frame.assert_awaited_once_with(fresh=True)
    assert not fountain.in_box(hits[0], BOUNDS)  # The old exact bounds miss it.

    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(
        markers=AsyncMock(return_value=hits),
        map_ready=AsyncMock(return_value=True),
        capture_evidence=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    if reached:
        await fountain.walk_to(game, "minimap_tower", BOUNDS, "a", arrival_tolerance=tolerance, continuous=False)
        game.browser.input.hold.assert_not_awaited()
        game.capture_evidence.assert_awaited_once()
    else:
        with pytest.raises(TaskError) as error:
            await fountain.walk_to(game, "minimap_tower", BOUNDS, "a", continuous=False)
        assert error.value.code == "route_stalled"
        assert game.browser.input.hold.await_count == 6


async def test_only_owner_two_legs_opt_in_without_extending_motion_limits(monkeypatch):
    monkeypatch.setattr(city, "teleport_owner_tower", AsyncMock())
    monkeypatch.setattr(city, "recenter", AsyncMock())
    alignment = AsyncMock()
    monkeypatch.setattr(movement, "align_landmark", alignment)
    walk = AsyncMock()
    monkeypatch.setattr(city, "walk_to", walk)
    game = SimpleNamespace(
        find=AsyncMock(return_value=True), capture_evidence=AsyncMock(), wait_map=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    await city.navigate_owner_cafe(game)
    walk.assert_awaited_once()
    assert walk.await_args.kwargs['arrival_tolerance'] == 1
    assert walk.await_args.kwargs["motion_limit"] == 15
    # Dec 28: the tower moves left to x=115, then only y changes while climbing.
    bounds = walk.await_args.args[2]
    hit = TextHit("minimap_tower", .97, 121/1920, 173.5/1080, .01, .02)
    assert fountain.in_box(hit, bounds, tolerance=1)
    planter = TextHit("minimap_tower", .97, 124/1920, 172.5/1080, .01, .02)
    assert not fountain.in_box(planter, bounds, tolerance=1)
    assert bounds[0] - 1 > 116
    alignment.assert_awaited_once_with(game, "minimap_tower", (113, 163.5), tolerance=1)
    game.browser.input.hold.assert_awaited_once_with("w", 0.55)


@pytest.mark.parametrize("entry_step", [4, None])
async def test_door_probes_stop_immediately_on_cafe_hud_or_at_limit(monkeypatch, entry_step):
    monkeypatch.setattr(city, "teleport_owner_tower", AsyncMock())
    monkeypatch.setattr(city, "recenter", AsyncMock())
    monkeypatch.setattr(city, "walk_to", AsyncMock())
    monkeypatch.setattr(movement, "align_landmark", AsyncMock())
    monkeypatch.setattr(city, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    controls = SimpleNamespace(hold=AsyncMock())

    async def find(label, *args, **kwargs):
        if label == "库存":
            assert kwargs["fresh"]
            return controls.hold.await_count >= 2
        assert label == "收入"
        return controls.hold.await_count == entry_step

    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls), find=find,
        wait_map=AsyncMock(), capture_evidence=AsyncMock(),
    )
    if entry_step:
        await city.navigate_owner_cafe(game)
        game.capture_evidence.assert_awaited_once_with("owner_cafe_entered")
    else:
        with pytest.raises(TaskError) as error:
            await city.navigate_owner_cafe(game)
        assert error.value.code == "owner_door_unconfirmed"
        game.capture_evidence.assert_not_awaited()
    assert controls.hold.await_args_list == [call("w", 0.55)] * (entry_step or 6)


@pytest.mark.parametrize("code", ["route_stalled", "route_timeout", "route_landmark_missing", "account_in_use"])
async def test_stall_checks_for_wall_without_restarting_or_entering(monkeypatch, code):
    from cloud_nte.game.modules.overworld import overworld_field

    monkeypatch.setattr(city, "teleport_owner_tower", AsyncMock())
    monkeypatch.setattr(city, "recenter", AsyncMock())
    walk = AsyncMock(side_effect=TaskError(code, "stop"))
    monkeypatch.setattr(city, "walk_to", walk)
    release = AsyncMock()
    monkeypatch.setattr(overworld_field, "release_wall", release)
    align = AsyncMock()
    monkeypatch.setattr(movement, "align_landmark", align)
    game = SimpleNamespace()
    with pytest.raises(TaskError) as error:
        await city.navigate_owner_cafe(game)
    assert error.value.code == code
    assert release.await_count == int(code in {"route_stalled", "route_timeout"})
    walk.assert_awaited_once()
    align.assert_not_awaited()


async def test_door_probe_releases_input_before_any_forward_entry(monkeypatch):
    monkeypatch.setattr(city, "teleport_owner_tower", AsyncMock())
    monkeypatch.setattr(city, "recenter", AsyncMock())
    alignment = AsyncMock()
    monkeypatch.setattr(movement, "align_landmark", alignment)
    monkeypatch.setattr(city, "walk_to", AsyncMock())
    controls = SimpleNamespace(release=AsyncMock(), hold=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        capture_evidence=AsyncMock(),
        find=AsyncMock(),
    )
    await city.navigate_owner_cafe(game, stop_at_door=True)
    controls.release.assert_awaited_once()
    controls.hold.assert_not_awaited()
    game.find.assert_not_awaited()
    game.capture_evidence.assert_awaited_once_with("owner_door_approach")
