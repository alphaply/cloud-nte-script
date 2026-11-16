import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import targets
from cloud_nte.game.navigation import approach_interaction
from cloud_nte.game.visual import TextHit


@pytest.fixture
def navigation_frame(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(targets, "time", SimpleNamespace(
        monotonic=lambda: clock[0], perf_counter=time.perf_counter,
    ))

    async def frame(*, fresh):
        assert fresh
        clock[0] += 2
        return SimpleNamespace()

    return frame


async def test_missing_waypoint_keeps_last_observed_direction_then_walks_when_centered(monkeypatch, navigation_frame):
    marker = TextHit("treasure", 0.9, 0.13, 0.6, 0.02, 0.02)
    middle = TextHit("treasure", 0.9, 0.5, 0.6, 0.02, 0.02)
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=navigation_frame),
        find=AsyncMock(side_effect=[None, None, None, interaction]),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(side_effect=[[marker], [], [middle]]))
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    assert await targets.approach_treasure(game) == interaction
    assert all(call.args[1] < 0 for call in turns.await_args_list)
    assert turns.await_count == 1
    game.browser.input.hold.assert_awaited_once_with("w", 0.45)


async def test_missing_centered_waypoint_reobserves_without_blind_forward_or_turn(monkeypatch, navigation_frame):
    middle = TextHit("treasure", 0.9, 0.5, 0.6, 0.02, 0.02)
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=navigation_frame),
        find=AsyncMock(side_effect=[None, None, None, interaction]),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(side_effect=[[middle], [], []]))
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    assert await targets.approach_treasure(game) == interaction
    turns.assert_not_awaited()
    game.browser.input.hold.assert_awaited_once_with("w", 0.45)


async def test_persistently_lost_waypoint_uses_bounded_neighbourhood_then_stops(monkeypatch, navigation_frame):
    left = TextHit("treasure", 0.9, 0.25, 0.6, 0.02, 0.02)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=navigation_frame),
        find=AsyncMock(return_value=None),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(side_effect=[[left]] + [[]] * 7))
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    with pytest.raises(TaskError) as failure:
        await targets.approach_treasure(game)
    assert failure.value.code == "treasure_unreachable"
    assert [call.args[1] for call in turns.await_args_list][1:] == [-20, 40, -60, 80]
    game.browser.input.hold.assert_not_awaited()
    game.capture_evidence.assert_awaited_once()


async def test_moderate_bearing_turns_and_approaches_without_repeated_fine_alignment(monkeypatch, navigation_frame):
    marker = TextHit("treasure", 0.9, 0.645, 0.385, 0.02, 0.02)
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=navigation_frame),
        find=AsyncMock(side_effect=[None, interaction]),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(return_value=[marker]))
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    assert await targets.approach_treasure(game) == interaction
    assert 0 < turns.await_args.args[1] <= 60
    game.browser.input.hold.assert_awaited_once_with("w", 0.25)
    assert "interaction_ocr_ms" in game.treasure_navigation_performance


@pytest.mark.parametrize("target_x,step_seconds", [(0.5, 0.45), (0.645, 0.25)])
async def test_short_step_rechecks_next_fresh_frame_before_walking_past_prompt(monkeypatch, target_x, step_seconds):
    clock = [0.0]
    frame_number = [0]
    interaction_reads = []
    movement_frames = []
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    monkeypatch.setattr(targets, "time", SimpleNamespace(
        monotonic=lambda: clock[0], perf_counter=time.perf_counter,
    ))

    async def frame(*, fresh):
        assert fresh
        frame_number[0] += 1
        clock[0] += 0.1
        # The interaction appears only immediately after the first step.
        assert frame_number[0] <= 2, "must stop on the first interaction frame"
        return SimpleNamespace()

    async def find(*args, **kwargs):
        assert not kwargs.get("fresh"), "reuse this cycle's new frame"
        interaction_reads.append(frame_number[0])
        return interaction if frame_number[0] == 2 else None

    async def hold(key, seconds):
        assert key == "w" and seconds == step_seconds
        movement_frames.append(frame_number[0])
        clock[0] += seconds

    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frame), find=AsyncMock(side_effect=find),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock(side_effect=hold))),
    )
    marker = TextHit("treasure", 0.95, target_x, 0.385, 0.02, 0.02)
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(return_value=[marker]))
    monkeypatch.setattr(targets, "turn", AsyncMock())
    assert await targets.approach_treasure(game) == interaction
    assert clock[0] < 1.5
    assert interaction_reads == [1, 2] and movement_frames == [1]
    assert game.frame.await_count == 2


async def test_pure_turning_still_throttles_interaction_ocr(monkeypatch):
    clock = [0.0]
    frame_number = [0]
    interaction_reads = []
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    monkeypatch.setattr(targets, "time", SimpleNamespace(
        monotonic=lambda: clock[0], perf_counter=time.perf_counter,
    ))

    async def frame(*, fresh):
        assert fresh
        frame_number[0] += 1
        clock[0] = 2.0 if frame_number[0] == 4 else clock[0] + 0.1
        return SimpleNamespace()

    async def find(*args, **kwargs):
        interaction_reads.append(frame_number[0])
        return interaction if frame_number[0] == 4 else None

    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frame), find=AsyncMock(side_effect=find),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    marker = TextHit("treasure", 0.95, 0.2, 0.385, 0.02, 0.02)
    monkeypatch.setattr(targets, "observed_waypoints", AsyncMock(return_value=[marker]))
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    assert await targets.approach_treasure(game) == interaction
    assert interaction_reads == [1, 4] and turns.await_count == 3
    game.browser.input.hold.assert_not_awaited()


async def test_entrance_rechecks_same_frame_before_walking_past_prompt():
    interaction = TextHit("兔子洞", 0.85, 0.65, 0.55, 0.1, 0.02)
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, interaction]),
        press=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    await approach_interaction(game, "兔子洞")
    game.press.assert_awaited_once_with("f", settle=1.5)
    game.browser.input.hold.assert_not_awaited()
