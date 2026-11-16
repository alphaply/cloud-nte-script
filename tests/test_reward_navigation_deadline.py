from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import targets
from cloud_nte.game.visual import TextHit
from cloud_nte.vision import Vision


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        targets,
        "time",
        SimpleNamespace(
            monotonic=lambda: state.now,
            perf_counter=lambda: state.now,
        ),
    )
    return state


@pytest.mark.parametrize("x,seconds", [(0.5, 0.45), (0.645, 0.25)])
@pytest.mark.parametrize("arrived", [True, False])
async def test_last_step_at_deadline_gets_one_readonly_fresh_confirmation(
    monkeypatch, clock, x, seconds, arrived
):
    interaction = TextHit("领取纪念品", 0.99, 0.66, 0.55, 0.08, 0.03)

    async def marker(*args):
        clock.now = 0.85
        return [TextHit("treasure", 0.95, x, 0.6, 0.02, 0.02)]

    async def hold(key, duration):
        assert key == "w" and duration == seconds
        clock.now += duration

    game = SimpleNamespace(
        frame=AsyncMock(),
        find=AsyncMock(side_effect=[None, interaction if arrived else None]),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock(side_effect=hold))),
    )
    markers, turns = AsyncMock(side_effect=marker), AsyncMock()
    monkeypatch.setattr(targets, "observed_waypoints", markers)
    monkeypatch.setattr(targets, "turn", turns)
    if arrived:
        assert await targets.approach_treasure(game, timeout=1) == interaction
        game.capture_evidence.assert_not_awaited()
    else:
        with pytest.raises(TaskError) as failure:
            await targets.approach_treasure(game, timeout=1)
        assert failure.value.code == "treasure_unreachable"
        game.capture_evidence.assert_awaited_once()
    assert game.frame.await_count == game.find.await_count == 2
    assert all(call.kwargs == {"fresh": True} for call in game.frame.await_args_list)
    assert game.browser.input.hold.await_count == markers.await_count == 1
    assert turns.await_count == int(x != 0.5)


@pytest.mark.parametrize("expired_in", ["interaction", "markers_present", "markers_absent"])
async def test_read_finishing_after_deadline_never_emits_more_input(monkeypatch, clock, expired_in):
    async def find(*args, **kwargs):
        if expired_in == "interaction":
            clock.now = 2

    async def marker(*args):
        clock.now = 2
        return (
            []
            if expired_in == "markers_absent"
            else [TextHit("treasure", 0.95, 0.645, 0.6, 0.02, 0.02)]
        )

    game = SimpleNamespace(
        frame=AsyncMock(),
        find=AsyncMock(side_effect=find),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    markers, turns = AsyncMock(side_effect=marker), AsyncMock()
    monkeypatch.setattr(targets, "observed_waypoints", markers)
    monkeypatch.setattr(targets, "turn", turns)
    with pytest.raises(TaskError):
        await targets.approach_treasure(game, timeout=1)
    turns.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()
    assert game.frame.await_count == 1
    assert markers.await_count == int(expired_in != "interaction")


async def test_turn_exhausting_budget_cannot_be_followed_by_forward_step(monkeypatch, clock):
    async def turn(*args):
        clock.now = 2

    game = SimpleNamespace(
        frame=AsyncMock(),
        find=AsyncMock(return_value=None),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(targets, "turn", turn)
    monkeypatch.setattr(
        targets,
        "observed_waypoints",
        AsyncMock(
            return_value=[
                TextHit("treasure", 0.95, 0.645, 0.6, 0.02, 0.02),
            ]
        ),
    )
    with pytest.raises(TaskError):
        await targets.approach_treasure(game, timeout=1)
    game.browser.input.hold.assert_not_awaited()
    assert game.frame.await_count == 1


def test_real_arc_last_step_interaction_is_readable_in_existing_roi():
    import cv2

    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    image = cv2.imread(
        str(
            Path(__file__).parent
            / "fixtures"
            / "reward_navigation"
            / "arc_last_step_interaction.png"
        )
    )
    result = Vision(runtime).text(image)
    assert any(
        text == "领取纪念品" and score >= 0.85
        for text, score in zip(result["texts"], result["scores"])
    )
