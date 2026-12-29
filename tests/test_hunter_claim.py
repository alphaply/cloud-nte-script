from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, Run, RunEvent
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


async def test_claim_requires_feedback_and_deducts_without_map(claim, monkeypatch):
    game, info, ledger = claim
    monkeypatch.setattr(hunter_rewards, "wait_claim_feedback", AsyncMock())
    receipt = await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert receipt["reward_verified"] and receipt["before"] == 243 and receipt["after"] == 183
    assert ledger.spent == 60 and ledger.claims == 1 and ledger.receipts == [receipt]
    assert info["confirmed_claim"] == receipt
    game.tap.assert_awaited_once()
    game.guide.assert_not_awaited()
    game.press.assert_not_awaited()
    navigation.read_stamina.assert_awaited_once_with(game, (.75, 0, .22, .10))
    game.dismiss_reward.assert_awaited_once()
    assert ledger.current_stamina == 183
    readings = [c.args[0]["details"] for c in game.ctx.emit.call_args_list
                if c.args[0]["type"] == "account_observation"]
    assert [(r["value"], r["capacity"], r["source"]) for r in readings] == [
        (183, 360, "stamina_claim_deducted")
    ]
    assert game.ctx.hunter_claim_submission is None


@pytest.mark.parametrize("feedback", ["expired", "unknown"])
async def test_failed_or_ambiguous_submit_is_not_replayed(claim, monkeypatch, feedback):
    game, _, ledger = claim
    error = TaskError("hunter_claim_" + feedback, feedback)
    monkeypatch.setattr(hunter_rewards, "wait_claim_feedback", AsyncMock(side_effect=error))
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


@pytest.mark.parametrize("label", ["获得道具", "获得奖励", "获得物品", "奖励获得"])
async def test_real_feedback_gate_and_legacy_balance_crop(claim, label):
    game, _, ledger = claim
    navigation.read_stamina.side_effect = [TaskError("stamina_unreadable", "miss"), (120, 300)]
    game.texts.side_effect = [
        [hit("是否消耗60「本性像素」领取奖励")], [hit("确认")], [hit(label)]
    ]
    await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert ledger.current_stamina == 60 and ledger.capacity == 300
    assert navigation.read_stamina.await_count == 2
    navigation.read_stamina.assert_awaited_with(game, (.81, .015, .09, .06))
    game.press.assert_not_awaited()


async def test_closed_popup_required_even_when_debit_already_confirmed(claim, monkeypatch):
    game, info, ledger = claim
    monkeypatch.setattr(hunter_rewards, "wait_claim_feedback", AsyncMock())
    game.dismiss_reward.return_value = False
    with pytest.raises(TaskError, match="弹窗已关闭"):
        await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert ledger.spent == 60 and info["confirmed_claim"]["reward_verified"]
    assert game.ctx.pending_reward is None
    game.tap.assert_awaited_once()


async def test_expired_toast_ends_wait_immediately():
    game = SimpleNamespace(
        texts=AsyncMock(return_value=[hit("来晚了，炭团的谢礼已被回收，下次早点来看看吧。")]),
        capture_evidence=AsyncMock(),
    )
    with pytest.raises(TaskError) as error:
        await hunter_rewards.wait_claim_feedback(game)
    assert error.value.code == "hunter_drop_expired"
    game.texts.assert_awaited_once()


@pytest.mark.parametrize("expired", [True, False])
async def test_only_explicit_expiry_releases_the_next_task(claim, client, account, expired, monkeypatch):
    game, info, ledger = claim
    controller = client.app.state.controller
    with controller.sessions.begin() as db:
        run_id = controller.enqueue(db, account["id"], "stamina_farm", {}).id

    async def persist(kind, identity, details):
        active = {"events": Queue(), "commands": Queue(), "expected_uid": account["expected_uid"]}
        active["events"].put({"type": "automation_state", "kind": kind, "id": "ack",
                              "identity": identity, "details": details})
        with controller.sessions.begin() as db:
            controller.drain_events(db, db.get(Run, run_id), active)
        assert active["commands"].get_nowait()["accepted"]

    game.ctx.persist_state = persist
    if expired:
        game.texts.side_effect = [[hit("是否消耗60「本性像素」领取奖励")], [hit("确认")],
                                  [hit("来晚了，炭团的谢礼已被回收")]]
    else:
        monkeypatch.setattr(hunter_rewards, "wait_claim_feedback",
                            AsyncMock(side_effect=TaskError("hunter_claim_unconfirmed", "未确认")))
    with pytest.raises(TaskError) as error:
        await hunter_rewards.claim_reward(*claim, dialog_open=True)
    assert error.value.code == ("hunter_drop_expired" if expired else "hunter_claim_unconfirmed")
    assert not ledger.spent and not ledger.receipts and "confirmed_claim" not in info
    game.tap.assert_awaited_once()
    assert bool(game.ctx.pending_reward) is not expired
    assert bool(game.ctx.hunter_claim_submission) is not expired
    with controller.sessions.begin() as db:
        first = db.get(Run, run_id)
        controller.finish(db, first, {"status": "failed", "code": error.value.code})
        entries = [e for e in db.scalars(select(RunEvent).order_by(RunEvent.id))
                   if "reward_submission" in e.details]
        records = [e.details["reward_submission"] for e in entries]
        assert len(records) == (2 if expired else 1)
        assert records[0]["pending"] and records[0]["id"] == records[-1]["id"]
        if expired:
            assert "未领取" in entries[-1].message and records[-1]["claimed"] is False
        retry = controller.enqueue(db, account["id"], "stamina_farm", {})
        state = controller._worker_spec(db, retry, db.get(Account, account["id"]))["account_state"]
        assert ("pending_reward" in state) is not expired


async def test_unknown_feedback_has_bounded_read_only_wait(monkeypatch):
    times = iter([0, 0, 0.5, 1.1])
    monkeypatch.setattr(hunter_rewards, "time", SimpleNamespace(monotonic=lambda: next(times)))
    game = SimpleNamespace(texts=AsyncMock(return_value=[]), capture_evidence=AsyncMock())
    with pytest.raises(TaskError) as error:
        await hunter_rewards.wait_claim_feedback(game, timeout=1)
    assert error.value.code == "hunter_claim_unconfirmed"
    assert game.texts.await_count == 2
