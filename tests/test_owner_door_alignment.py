"""The observed entrance needs a tighter target and measured short final steps."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.daily import fountain
from cloud_nte.runtime.browser import TaskError

DOOR_BOUNDS = (87, 142, 89, 143)


def hit(x, y):
    return TextHit("minimap_tower", 0.99, x / 1920, y / 1080, 0.01, 0.02)


def game_for_position(position, on_hold=None):
    async def markers(*args, **kwargs):
        assert kwargs["fresh"]
        return [hit(position.x, position.y)]

    return SimpleNamespace(
        markers=AsyncMock(side_effect=markers),
        map_ready=AsyncMock(return_value=True),
        capture_evidence=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock(side_effect=on_hold))),
    )


@pytest.fixture(autouse=True)
def no_wall_wait(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))


@pytest.mark.parametrize(
    "name,y,accepted",
    [
        ("door_early_minimap", 145, False),
        ("door_aligned_143_minimap", 143, True),
        ("door_aligned_142_minimap", 142, True),
    ],
)
async def test_actual_entrance_positions_require_the_narrow_arrival_band(name, y, accepted):
    crop = load_template(Path(__file__).parent / f"fixtures/owner_route/{name}.png")
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[25:250, 40:260] = crop
    reader = SimpleNamespace(
        frame=AsyncMock(
            return_value=SimpleNamespace(
                pixels=pixels,
                width=1920,
                height=1080,
            )
        )
    )
    hits = await VisualGame.markers(reader, "minimap_tower", fountain.MINIMAP)
    assert len(hits) == 1 and hits[0].score > 0.99
    assert hits[0].y * 1080 == pytest.approx(y)
    assert fountain.in_box(hits[0], DOOR_BOUNDS, tolerance=0.5) is accepted
    game = game_for_position(SimpleNamespace(x=hits[0].x * 1920, y=y))
    if accepted:
        await fountain.walk_to(
            game,
            "minimap_tower",
            DOOR_BOUNDS,
            "d",
            continuous=False, motion_limit=6,
            arrival_tolerance=0.5,
            fine_distance=5,
        )
        game.browser.input.hold.assert_not_awaited()
    else:
        with pytest.raises(TaskError) as error:
            await fountain.walk_to(
                game,
                "minimap_tower",
                DOOR_BOUNDS,
                "d",
                continuous=False, motion_limit=6,
                arrival_tolerance=0.5,
                fine_distance=5,
            )
        assert error.value.code == "route_stalled"
        assert game.browser.input.hold.await_args_list[0].args == ("d", 0.2)


async def test_subpixel_progress_accumulates_and_does_not_false_stall_after_three_seconds():
    position = SimpleNamespace(x=88.5, y=151.0)

    async def hold(key, seconds):
        assert key == "d" and seconds == 0.2
        position.y = round(position.y - seconds * 2, 6)

    game = game_for_position(position, hold)
    await fountain.walk_to(
        game,
        "minimap_tower",
        DOOR_BOUNDS,
        "d",
        continuous=False, motion_limit=6,
        fine_distance=20,
    )
    assert game.browser.input.hold.await_count == 20
    assert sum(call.args[1] for call in game.browser.input.hold.await_args_list) == pytest.approx(4)
    assert position.y == 143


async def test_only_near_target_switches_from_default_half_second_to_microsteps():
    position = SimpleNamespace(x=88.5, y=153.0)

    async def hold(key, seconds):
        position.y = round(position.y - seconds * 5, 6)

    game = game_for_position(position, hold)
    await fountain.walk_to(
        game,
        "minimap_tower",
        DOOR_BOUNDS,
        "d",
        continuous=False, motion_limit=6,
        fine_distance=5,
    )
    assert [call.args[1] for call in game.browser.input.hold.await_args_list] == [0.5, 0.5] + [
        0.2
    ] * 5


@pytest.mark.parametrize("fine_distance,step,count", [(0, 0.5, 6), (5, 0.2, 15)])
async def test_actual_motion_time_limits_stationary_input_to_three_seconds(
    fine_distance, step, count
):
    game = game_for_position(SimpleNamespace(x=88.5, y=145))
    with pytest.raises(TaskError) as error:
        await fountain.walk_to(
            game,
            "minimap_tower",
            DOOR_BOUNDS,
            "d",
            continuous=False, motion_limit=6,
            fine_distance=fine_distance,
        )
    assert error.value.code == "route_stalled"
    assert game.browser.input.hold.await_count == count
    assert all(call.args[1] == step for call in game.browser.input.hold.await_args_list)
    assert sum(call.args[1] for call in game.browser.input.hold.await_args_list) == pytest.approx(3)


@pytest.mark.parametrize(
    "limit,fine_distance,maximum_step", [(15, 0, 0.5), (6, 500, 0.2), (0.55, 500, 0.2)]
)
async def test_cumulative_motion_never_exceeds_original_budget(limit, fine_distance, maximum_step):
    position = SimpleNamespace(x=88.5, y=200)

    async def hold(key, seconds):
        position.x += seconds * 10  # Clear progress, but never at the entrance.

    game = game_for_position(position, hold)
    with pytest.raises(TaskError) as error:
        await fountain.walk_to(
            game,
            "minimap_tower",
            DOOR_BOUNDS,
            "d",
            continuous=False, motion_limit=limit,
            fine_distance=fine_distance,
        )
    assert error.value.code == "route_timeout"
    durations = [call.args[1] for call in game.browser.input.hold.await_args_list]
    assert all(0 < seconds <= maximum_step for seconds in durations)
    assert sum(durations) == pytest.approx(limit)
