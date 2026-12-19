from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.daily import daily
from cloud_nte.runtime.browser import TaskError


def hit(text, x=0.217, y=0.223, score=0.99):
    return TextHit(text, score, x, y, 0.03, 0.05)


@pytest.mark.parametrize("value", [0, 30, 70, 100])
async def test_current_activity_is_separate_from_reward_thresholds(value):
    game = SimpleNamespace(
        texts=AsyncMock(
            return_value=[
                hit(str(value)),
                hit("活跃度", y=0.261),
                hit("20", x=0.356, y=0.265),
                hit("100", x=0.857, y=0.265),
            ]
        )
    )
    assert await daily.read_activity(game) == value


@pytest.mark.parametrize(
    "values",
    [
        [hit("20", x=0.356), hit("活跃度", y=0.261)],
        [hit("0")],
        [hit("0"), hit("100"), hit("活跃度", y=0.261)],
        [hit("101"), hit("活跃度", y=0.261)],
        [hit("0"), hit("活跃度", y=0.19)],
        [hit("0", score=0.6), hit("活跃度", y=0.261)],
    ],
)
async def test_missing_ambiguous_or_unlabelled_activity_stops(monkeypatch, values):
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(texts=AsyncMock(return_value=values))
    with pytest.raises(TaskError) as error:
        await daily.read_activity(game)
    assert error.value.code == "activity_unreadable"


async def test_isolated_zero_requires_two_labelled_frames_when_header_ocr_misses_it():
    header = [hit("活跃度", y=.261), hit("20", x=.356, y=.265)]
    digit = [hit("0", score=.70)]
    game = SimpleNamespace(texts=AsyncMock(side_effect=[header, digit, header, digit]))
    assert await daily.read_activity(game) == 0
    assert [call.kwargs["fresh"] for call in game.texts.await_args_list] == [True, False, True, False]
    assert game.texts.await_args.args == ((.190, .190, .060, .062),)


async def test_claim_waits_for_counter_animation_without_second_click(monkeypatch):
    monkeypatch.setattr(daily, "read_activity", AsyncMock(side_effect=[0, 0, 30]))
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(tap=AsyncMock())
    assert await daily.claim_activity(game, hit("领取"), 0) == 30
    game.tap.assert_awaited_once()


async def test_unchanged_counter_never_repeats_claim(monkeypatch):
    monkeypatch.setattr(daily, "read_activity", AsyncMock(return_value=0))
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(daily, "time", SimpleNamespace(monotonic=iter([0, 0, 7]).__next__))
    game = SimpleNamespace(tap=AsyncMock(), ctx=Mock())
    assert await daily.claim_activity(game, hit("领取"), 0) == 0
    game.ctx.log.assert_called_once()
    game.tap.assert_awaited_once()


def reward_game():
    return SimpleNamespace(
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        dismiss_reward=AsyncMock(),
        capture_evidence=AsyncMock(),
    )


async def test_batched_rewards_are_all_recorded_without_clicking_claimed_tiers(monkeypatch):
    game = reward_game()
    marks = AsyncMock(side_effect=[set(), {20, 40, 60}])
    monkeypatch.setattr(daily, "activity_reward_marks", marks)
    assert await daily.collect_activity_rewards(game, 70) == ([20, 40, 60], 1)
    game.tap.assert_awaited_once()


async def test_delayed_reward_title_is_awaited_before_closing(monkeypatch):
    game = reward_game()
    title_seen = False

    async def appear(*args, **kwargs):
        nonlocal title_seen
        title_seen = True

    async def close():
        assert title_seen, "The early one-shot dismiss missed the live reward popup"

    game.wait_text.side_effect = appear
    game.dismiss_reward.side_effect = close
    monkeypatch.setattr(daily, "activity_reward_marks", AsyncMock(side_effect=[set(), {20}]))
    assert await daily.collect_activity_rewards(game, 20) == ([20], 1)


async def test_delayed_reward_checkmark_does_not_repeat_claim(monkeypatch):
    game = reward_game()
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(daily, "activity_reward_marks", AsyncMock(side_effect=[set(), set(), {20}]))
    assert await daily.collect_activity_rewards(game, 20) == ([20], 1)
    game.tap.assert_awaited_once()


async def test_reward_overlay_cleanup_failure_keeps_positive_receipt(monkeypatch):
    game = reward_game()
    game.dismiss_reward.side_effect = TaskError("reward_popup_not_closed", "未关闭")
    monkeypatch.setattr(daily, "activity_reward_marks", AsyncMock(return_value=set()))
    with pytest.raises(TaskError) as error:
        await daily.collect_activity_rewards(game, 70)
    assert error.value.details == {
        "activity": 70,
        "thresholds": [],
        "reward_batches": 1,
        "reward_verified": True,
    }
    game.tap.assert_awaited_once()


async def test_missing_reward_does_not_claim_success_or_click_again(monkeypatch):
    game = reward_game()
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "无奖励弹窗")
    monkeypatch.setattr(daily, "activity_reward_marks", AsyncMock(return_value=set()))
    with pytest.raises(TaskError) as error:
        await daily.collect_activity_rewards(game, 70)
    assert not error.value.details["reward_verified"]
    assert error.value.details["thresholds"] == []
    game.tap.assert_awaited_once()
    game.dismiss_reward.assert_not_awaited()


async def test_already_claimed_activity_never_clicks_reward(monkeypatch):
    game = reward_game()
    monkeypatch.setattr(daily, "activity_reward_marks", AsyncMock(return_value={20, 40, 60}))
    assert await daily.collect_activity_rewards(game, 70) == ([], 0)
    game.tap.assert_not_awaited()


async def test_activity_rewards_also_claims_f2_battle_pass_missions_and_level_rewards(monkeypatch):
    async def fake_find(labels, region=None, **kwargs):
        if labels in ("每日任务", "每周任务", "每期任务"):
            return TextHit(labels, 0.99, 0.22, 0.3, 0.08, 0.03)
        if region == (0.60, 0.76, 0.36, 0.16) and labels == ["全部领取", "领取全部", "一键领取"]:
            # Claim only on the first call (每日任务)
            fake_find.mission_calls += 1
            return TextHit("全部领取", 0.99, 0.855, 0.826, 0.12, 0.04) if fake_find.mission_calls == 1 else None
        if region == (0.58, 0.75, 0.29, 0.14):
            return TextHit("领取奖励", 0.99, 0.72, 0.82, 0.12, 0.04)
        return None

    fake_find.mission_calls = 0
    game = SimpleNamespace(
        guide=AsyncMock(),
        ensure_map=AsyncMock(),
        press=AsyncMock(),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        dismiss_reward=AsyncMock(),
        capture_evidence=AsyncMock(),
        find=AsyncMock(side_effect=fake_find),
        ctx=SimpleNamespace(log=lambda *_args, **_kw: None),
    )
    monkeypatch.setattr(daily, "read_activity", AsyncMock(return_value=100))
    monkeypatch.setattr(daily, "collect_activity_rewards", AsyncMock(return_value=([], 0)))
    result = await daily.activity_rewards(game)
    assert result.status == "succeeded" and result.verified
    assert result.details["battle_pass"] == {"mission_claims": 1, "reward_claimed": True}
    game.press.assert_awaited_once_with("F2")
    assert game.dismiss_reward.await_count == 2


@pytest.mark.parametrize(
    ("missions", "level", "label"),
    [(1, False, "任务奖励"), (0, True, "等级奖励"), (1, True, "任务及等级奖励")],
)
async def test_activity_summary_only_names_collected_rewards(monkeypatch, missions, level, label):
    game = SimpleNamespace(
        guide=AsyncMock(), capture_evidence=AsyncMock(), ensure_map=AsyncMock(), press=AsyncMock()
    )
    monkeypatch.setattr(daily, "read_activity", AsyncMock(return_value=100))
    monkeypatch.setattr(daily, "collect_activity_rewards", AsyncMock(return_value=([80, 100], 1)))
    bp = {"mission_claims": missions, "reward_claimed": level}
    monkeypatch.setattr(daily, "claim_battle_pass_f2", AsyncMock(return_value=bp))
    result = await daily.activity_rewards(game)
    assert result.message.endswith(f"已领取 F2 环期通行证{label}")
