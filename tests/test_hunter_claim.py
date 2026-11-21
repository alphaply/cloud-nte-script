from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import navigation, recovery
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import hunter_rewards
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.runtime.browser import TaskError


def hit(text):
    return TextHit(text, 0.99, 0.5, 0.5, 0.1, 0.03)


@pytest.fixture
def claim(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock()),
        wait_text=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)),
        find=AsyncMock(return_value=hit("确认")),
        tap=AsyncMock(),
        texts=AsyncMock(return_value=[hit("是否消耗60「本性像素」领取奖励")]),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        dismiss_reward=AsyncMock(),
        guide=AsyncMock(),
        press=AsyncMock(),
        wait_map=AsyncMock(),
    )
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(side_effect=[(243, 360), (183, 360)]))
    monkeypatch.setattr(recovery, "teleport_nearby_tower", AsyncMock())
    return game, {"reward_cost": 60, "target_name": "音霸魔王"}, StaminaLedger(60, 0)


async def test_claim_requires_both_reward_feedback_and_fresh_debit(claim, monkeypatch):
    game, info, ledger = claim
    monkeypatch.setattr(hunter_rewards, "wait_claim_feedback", AsyncMock())
    receipt = await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert receipt["reward_verified"] and receipt["before"] == 243 and receipt["after"] == 183
    assert ledger.spent == 60 and ledger.claims == 1 and ledger.receipts == [receipt]
    assert info["confirmed_claim"] == receipt
    game.tap.assert_awaited_once()
    game.guide.assert_not_awaited()
    game.press.assert_any_await("m")
    assert game.ctx.hunter_claim_submission is None


@pytest.mark.parametrize("feedback", ["expired", "unknown", "no_debit"])
async def test_failed_or_ambiguous_submit_is_not_replayed(claim, monkeypatch, feedback):
    game, _, ledger = claim
    error = None if feedback == "no_debit" else TaskError("hunter_claim_" + feedback, feedback)
    monkeypatch.setattr(hunter_rewards, "wait_claim_feedback", AsyncMock(side_effect=error))
    if feedback == "no_debit":
        navigation.read_stamina.side_effect = [(243, 360), (243, 360)]
    with pytest.raises(TaskError):
        await hunter_rewards.claim_reward(*claim, dialog_open=True)
    with pytest.raises(TaskError) as exc:
        await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert exc.value.code == "hunter_claim_pending"
    assert ledger.spent == 0 and not ledger.receipts
    game.tap.assert_awaited_once()


@pytest.mark.parametrize("cost,budget", [(80, 60), (60, 40)])
async def test_cost_or_budget_mismatch_never_submits(claim, cost, budget):
    game, info, ledger = claim
    game.texts.return_value = [hit(f"是否消耗{cost}「本性像素」领取奖励")]
    ledger.limit = budget
    with pytest.raises(TaskError):
        await hunter_rewards.claim_reward(*claim, dialog_open=True)
    game.tap.assert_not_awaited()
    assert getattr(game.ctx, "hunter_claim_submission", None) is None


async def test_expired_toast_ends_wait_immediately():
    game = SimpleNamespace(
        texts=AsyncMock(return_value=[hit("来晚了，炭团的谢礼已被回收，下次早点来看看吧。")]),
        capture_evidence=AsyncMock(),
    )
    with pytest.raises(TaskError) as error:
        await hunter_rewards.wait_claim_feedback(game)
    assert error.value.code == "hunter_drop_expired"
    game.texts.assert_awaited_once()


async def test_unknown_feedback_has_bounded_read_only_wait(monkeypatch):
    times = iter([0, 0, 0.5, 1.1])
    monkeypatch.setattr(hunter_rewards, "time", SimpleNamespace(monotonic=lambda: next(times)))
    game = SimpleNamespace(texts=AsyncMock(return_value=[]), capture_evidence=AsyncMock())
    with pytest.raises(TaskError) as error:
        await hunter_rewards.wait_claim_feedback(game, timeout=1)
    assert error.value.code == "hunter_claim_unconfirmed"
    assert game.texts.await_count == 2
