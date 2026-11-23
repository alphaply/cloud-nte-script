from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.planning import cultivation_decision, preview
from cloud_nte.game.modules.stamina.reward_panel import (
    Offer,
    RewardPanel,
    choose,
    inspect_panel,
    simulate,
    submit,
)
from cloud_nte.game.modules.stamina.weekly import receipt_week, weekly_available
from cloud_nte.planning.routine import RoutineConfig


@pytest.mark.parametrize("budget,requested,price", [(119, 2, 0), (120, 2, 120), (239, 2, 120),
                                                      (240, 2, 240), (240, 1, 120)])
def test_simulation_budget_and_bonus(budget, requested, price):
    panel = RewardPanel("模拟关卡", 1, (Offer("领取", 120, 1, .4, .6),
                                      Offer("双倍领取", 240, 2, .65, .6)), "活动奖励×2")
    ledger = StaminaLedger(budget, 20)
    offer = choose(panel, ledger, 260, portions=requested)
    event = simulate(panel, offer)
    assert event["estimated_cost"] == price
    assert not event["claim_submitted"] and ledger.claims == ledger.spent == ledger.weekly_claims == 0
    assert ledger.receipts == []


@pytest.mark.parametrize("state", ["unreadable", "empty", "configured"])
@pytest.mark.parametrize("fallback", ["stop", "list", "console"])
def test_fallback_requires_explicit_policy(state, fallback):
    read = SimpleNamespace(state=state, blocked=[], targets=[], materials=[])
    decision, reason = cultivation_decision(RoutineConfig(after_cultivation=fallback), read)
    assert decision == fallback
    assert reason == {"empty":"cultivation_unset","unreadable":"cultivation_unreadable",
                      "configured":"cultivation_satisfied"}[state]


def test_weekly_uses_confirmed_account_receipts_and_remaining_separately():
    config = RoutineConfig(weekly={"weekly_limit": 1})
    state = {"weekly_receipts": {}}
    game = SimpleNamespace(ctx=SimpleNamespace(account_state=state))
    ledger = StaminaLedger(240, 0)
    assert weekly_available(game, config, ledger, 1)
    assert not weekly_available(game, config, ledger, 0)
    assert not weekly_available(game, config, ledger, None)
    state["weekly_receipts"][receipt_week(config)] = 1
    assert not weekly_available(game, config, ledger, 2)


async def test_read_120_240_panel_and_keep_activity_multiplier_separate():
    def label(text, x=.4):
        return TextHit(text, .99, x, .65, .03, .03)

    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=123)),
        wait_text=AsyncMock(), find=AsyncMock(side_effect=[label("领取奖励"), label("本性像素"), label("领取")]),
        texts=AsyncMock(side_effect=[[label("120")], [label("240"), label("双倍领取", .67), label("活动奖励×2")]]),
        tap=AsyncMock(), ctx=SimpleNamespace(emit=Mock()),
    )
    panel = await inspect_panel(game, "domain", {"target_name": "模拟关卡", "reward_cost": 120})
    selection = choose(panel, StaminaLedger(239, 0), 360, portions=2)
    assert selection.cost == 120 and selection.portions == 1
    assert simulate(panel, selection)["activity_bonus"] == "活动奖励×2"
    game.tap.assert_not_awaited()


async def test_submission_persists_before_browser_can_send_a_click(monkeypatch):
    from cloud_nte.game.modules.stamina import reward_panel
    from cloud_nte.runtime.browser import TaskError

    panel = RewardPanel("硬币记", 1, (Offer("领取", 40, 1, .4, .6),), None)
    monkeypatch.setattr(reward_panel, "inspect_panel", AsyncMock(return_value=panel))
    persist = AsyncMock(side_effect=TaskError("state_unconfirmed", "保存失败"))
    game = SimpleNamespace(ctx=SimpleNamespace(persist_state=persist), tap=AsyncMock())
    with pytest.raises(TaskError, match="保存失败"):
        await submit(game, "domain", {"target_name": "硬币记"}, StaminaLedger(120, 0), 120)
    assert persist.await_args.args[0] == "stamina_reward"
    game.tap.assert_not_awaited()


def test_draft_preview_retains_unsupported_rows_and_uses_remaining_budget():
    config = RoutineConfig(prefer_game_cultivation=False, stamina_budget=120, default_targets=[
        {"category": "hunter", "target_name": "未知历史目标", "runs": 1},
        {"category": "coins", "target_name": "硬币记", "runs": 4},
    ])
    plan = preview(config, None)
    disabled, coins = plan["items"]
    assert disabled["name"] == "未知历史目标" and disabled["planned_portions"] == 0 and disabled["status"]
    assert coins["planned_portions"] == 3 and coins["cost"] == 120


def test_preview_unlocks_weekly_cultivation_and_recommended_console_fallback():
    weekly_snapshot = {
        "state": "configured",
        "materials": [
            {
                "name": "空心花籽",
                "owned": 6,
                "needed": 8,
                "source": {"category": "weekly", "target_name": "贵腐巢母", "runs": 1},
            }
        ],
    }
    weekly_plan = preview(RoutineConfig(), weekly_snapshot)
    assert weekly_plan["decision"] == "cultivate"
    assert "贵腐巢母" in weekly_plan["current"]
    assert "暂不可用" not in weekly_plan["current"]

    console_plan = preview(RoutineConfig(after_cultivation="console"), {"state": "configured", "materials": []})
    assert console_plan["decision"] == "console"
    assert "培养推荐空幕" in console_plan["current"]

    empty_list_plan = preview(
        RoutineConfig(after_cultivation="list", default_targets=[]),
        {"state": "configured", "materials": []},
    )
    assert empty_list_plan["decision"] == "console"
    assert "培养计划推荐空幕" in empty_list_plan["next"]
