from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.combat.combat_resume import CombatResume
from cloud_nte.game.common.visual import TextHit
from cloud_nte.runtime.browser import TaskError


def frame(at):
    return SimpleNamespace(captured_at=at, frame_id=at)


def dialog(title="是否退出异象空间？", button="取消"):
    return [TextHit(title, 0.99, 0.5, 0.4, 0.3, 0.04), TextHit(button, 0.99, 0.4, 0.65, 0.08, 0.03)]


@pytest.fixture
def game():
    return SimpleNamespace(
        texts=AsyncMock(return_value=dialog()),
        tap=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(emit=Mock()),
    )


HUD = SimpleNamespace(active_slot=1, health_ratio=1)


async def test_known_exit_dialog_needs_two_reads_and_resume_needs_two_new_frames(game):
    watch = CombatResume()
    await watch.update(game, frame(0), HUD, True, 0)
    await watch.update(game, frame(1), HUD, False, 1)
    await watch.update(game, frame(4), HUD, False, 4)
    game.tap.assert_not_awaited()
    await watch.update(game, frame(5), HUD, False, 5)
    game.browser.input.release.assert_awaited_once()
    game.tap.assert_awaited_once_with(0.4, 0.65, settle=0)
    assert watch.pending_at == 5 and watch.missing_since == 1
    await watch.update(game, frame(6), HUD, True, 6)
    await watch.update(game, frame(6), HUD, True, 6.1)
    assert watch.confirmed == 0
    await watch.update(game, frame(6.2), HUD, True, 6.2)
    assert watch.confirmed == 1 and watch.pending_at is None
    assert [c.args[0]["details"]["kind"] for c in game.ctx.emit.call_args_list] == [
        "page_resume_requested",
        "page_resumed",
    ]


@pytest.mark.parametrize("hits", [dialog("技能选择"), dialog(button="确定"), []])
async def test_unknown_or_non_cancel_dialog_receives_no_input(game, hits):
    watch = CombatResume(seen_battle=True, missing_since=0)
    game.texts.return_value = hits
    for at in range(3, 15):
        await watch.update(game, frame(at), HUD, False, at)
    game.tap.assert_not_awaited()
    assert watch.attempts == 0


async def test_failed_resume_is_bounded_and_does_not_reset_original_timeout(game):
    watch = CombatResume(seen_battle=True, missing_since=0)
    for at in range(3, 15):
        await watch.update(game, frame(at), HUD, False, at)
    assert watch.attempts == game.tap.await_count == 2
    assert watch.confirmed == 0 and watch.missing_since == 0


async def test_stale_video_or_brief_animation_never_causes_recovery_click(game):
    watch = CombatResume(seen_battle=True, missing_since=0)
    await watch.update(game, frame(2), HUD, False, 2)
    await watch.update(game, frame(2), HUD, False, 4)
    game.texts.assert_not_awaited()


async def test_revive_item_dialog_is_cancelled_before_teleport_recovery(game):
    watch = CombatResume(seen_battle=True, missing_since=0)
    game.texts.return_value = [
        TextHit("使用复活道具", 0.99, 0.5, 0.235, 0.2, 0.04),
        TextHit("取消", 0.99, 0.39, 0.742, 0.08, 0.03),
        TextHit("使用", 0.99, 0.61, 0.742, 0.08, 0.03),
    ]
    game.wait_map = AsyncMock()
    await watch.update(game, frame(3), HUD, False, 3)
    game.tap.assert_not_awaited()
    with pytest.raises(TaskError) as error:
        await watch.update(game, frame(4), HUD, False, 4)
    assert error.value.code == "combat_party_down"
    game.tap.assert_awaited_once_with(0.39, 0.742, settle=0)
    game.wait_map.assert_awaited_once_with(timeout=5)
    assert game.ctx.emit.call_args.args[0]["details"]["kind"] == "revive_item_declined"


async def test_different_dialogs_do_not_share_one_confirmation(game):
    watch = CombatResume(seen_battle=True, missing_since=0)
    await watch.update(game, frame(3), HUD, False, 3)
    game.texts.return_value = [
        TextHit("使用复活道具", 0.99, 0.5, 0.235, 0.2, 0.04),
        TextHit("取消", 0.99, 0.39, 0.742, 0.08, 0.03),
    ]
    await watch.update(game, frame(4), HUD, False, 4)
    game.tap.assert_not_awaited()
