from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    game = SimpleNamespace(tap=AsyncMock())
    with pytest.raises(TaskError) as error:
        await daily.claim_activity(game, hit("领取"), 0)
    assert error.value.code == "activity_claim_unconfirmed"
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
