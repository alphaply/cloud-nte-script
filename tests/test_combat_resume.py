from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.combat import automatic_combat, continuous_combat
from cloud_nte.game.combat.combat_resume import CombatResume
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.game.common.visual import TextHit
from cloud_nte.planning.routine import CombatConfig
from cloud_nte.runtime.browser import TaskError
from tests.test_automatic_combat import fake_observer, hud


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


@pytest.mark.parametrize("title,button", [
    ("使用复活道具", "取消"),
    ("目前无法使用复活道具", "关闭"),
    ("由于挑战限制当前无法使用复活道具！", "我知道了"),
])
async def test_stalled_switch_declines_revive_even_with_visible_arena_hud(game, title, button):
    watch = CombatResume(continue_combat=True)
    await watch.update(game, frame(1), HUD, True, 1)
    game.texts.assert_not_awaited()
    watch.stalled_switch = True
    game.texts.return_value = [
        TextHit(title, 0.99, 0.5, 0.235, 0.2, 0.04),
        TextHit(button, 0.99, 0.39, 0.742, 0.08, 0.03),
        TextHit("使用", 0.99, 0.61, 0.742, 0.08, 0.03),
    ]
    await watch.update(game, frame(2), HUD, True, 2)
    await watch.update(game, frame(2), HUD, True, 2.5)
    game.tap.assert_not_awaited()
    assert await watch.update(game, frame(2.6), HUD, True, 2.6) == "revive_declined"
    game.browser.input.release.assert_awaited_once()
    game.tap.assert_awaited_once_with(0.39, 0.742, settle=0)
    watch.stalled_switch = False
    for at in (3.1, 3.2):
        await watch.update(game, frame(at), HUD, True, at)
    assert watch.confirmed == 0 and watch.pending_at is not None
    game.texts.return_value = []
    for at in (3.7, 3.8):
        await watch.update(game, frame(at), HUD, True, at)
    assert watch.confirmed == 1 and watch.pending_at is None
    assert game.tap.await_count == 1


@pytest.mark.parametrize("buttons", [
    (), ("确认",), ("使用",), ("知道了", "关闭"), ("取消", "确认记录"), ("关闭", "取消比较"),
])
async def test_denial_toast_ambiguous_action_or_score_comparison_is_never_clicked(game, buttons):
    watch = CombatResume(seen_battle=True, stalled_switch=True, continue_combat=True)
    game.texts.return_value = [TextHit("目前无法使用复活道具", 0.99, 0.5, 0.41, 0.2, 0.04)] + [
        TextHit(label, 0.99, 0.4 + i * 0.2, 0.65, 0.08, 0.03)
        for i, label in enumerate(buttons)
    ]
    for at in (1, 2, 3):
        await watch.update(game, frame(at), HUD, True, at)
    game.tap.assert_not_awaited()


async def test_changing_dismissal_label_requires_new_confirmation(game):
    watch = CombatResume(seen_battle=True, stalled_switch=True, continue_combat=True)
    for at, button in enumerate(("关闭", "知道了", "取消"), 1):
        game.texts.return_value = dialog("目前无法使用复活道具", button)
        await watch.update(game, frame(at), HUD, True, at)
    game.tap.assert_not_awaited()


async def test_blocked_switch_waits_for_recovery_then_uses_next_slot(game, monkeypatch):
    game.ctx.combat_party = ("甲", "乙", "丙")
    game.ctx.log = Mock()
    game.capture_evidence = AsyncMock()
    prompt = dialog("目前无法使用复活道具", "知道了")
    game.texts.side_effect = [prompt, prompt, []]
    planner = RotationPlanner(game.ctx.combat_party, CombatConfig(auto_dodge=False))
    observer = fake_observer(fresh=False, hud=hud(health=0.1))
    times = iter((101, 101.5, 101.6, 102, 102.1))
    observer.latest.captured_at = 100
    sent = []

    async def advance(_):
        observer.latest.captured_at = next(times)
        observer.latest.frame_id += 1

    async def send(_, decision):
        assert len(sent) < 3
        sent.append((decision.kind, decision.slot, observer.latest.captured_at))
        if decision.slot == 3:
            observer.hud = hud(3)
            if decision.kind == "skill":
                observer.outcome = "cleared"

    clock = SimpleNamespace(monotonic=lambda: observer.latest.captured_at)
    monkeypatch.setattr(continuous_combat, "time", clock)
    monkeypatch.setattr(continuous_combat, "asyncio", SimpleNamespace(sleep=advance))
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    result = await continuous_combat.fight(
        game, planner.config, evidence_prefix="decline", observer=observer, planner=planner,
        progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
    )
    game.tap.assert_awaited_once_with(0.4, 0.65, settle=0)
    assert sent == [("switch", 2, 100), ("switch", 3, 102.1), ("skill", 3, 102.1)]
    assert planner.slots[2].health == 0 and planner.slots[1].health > 0
    assert result["pages_resumed"] == result["switches_confirmed"] == 1
