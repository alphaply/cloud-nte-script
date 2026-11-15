from types import SimpleNamespace
from unittest.mock import AsyncMock

from cloud_nte.game import targets
from cloud_nte.game.navigation import approach_interaction
from cloud_nte.game.visual import TextHit


async def test_missing_waypoint_keeps_last_observed_direction_then_walks_when_centered(monkeypatch):
    marker = TextHit("treasure", 0.9, 0.13, 0.6, 0.02, 0.02)
    middle = TextHit("treasure", 0.9, 0.5, 0.6, 0.02, 0.02)
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, None, None, interaction]),
        markers=AsyncMock(side_effect=[[marker], [], [middle]]),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    turns = AsyncMock()
    monkeypatch.setattr(targets, "turn", turns)
    assert await targets.approach_treasure(game) == interaction
    assert all(call.args[1] < 0 for call in turns.await_args_list)
    assert turns.await_count == 2
    game.browser.input.hold.assert_awaited_once_with("w", 0.45)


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
