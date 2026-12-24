import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.combat import automatic_combat
from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import farming, hunter, weekly
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.planning import preview
from cloud_nte.game.modules.stamina.task import checklist_stamina
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError

ARACHNE = "永不谢幕的阿拉克涅"


@pytest.mark.parametrize("slot", [None, 4])
async def test_domain_teleports_out_of_world_combat_before_party_and_entry(monkeypatch, slot):
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    target = FarmTarget(category="character_exp", target_name="合订本", runs=4)
    config = RoutineConfig(combat_team_slot=slot)
    ledger = StaminaLedger(160, 0, planned_portions=4)
    info = {"target_name": target.target_name, "reward_cost": 40, "stamina": 212}
    order = Mock()
    for module, name, result in (
        (farming, "goto_domain", info),
        (automatic_combat, "prepare", None),
        (farming, "enter_domain", None),
        (farming, "fight", {"cleared": True}),
        (farming, "claim_domain", {"portions": 2}),
    ):
        action = AsyncMock(return_value=result)
        order.attach_mock(action, name)
        monkeypatch.setattr(module, name, action)

    await farming.domain_round(game, target, config, ledger)

    assert order.mock_calls == [
        call.goto_domain(game, target, ledger=ledger),
        call.prepare(game, config.combat, team_slot=slot),
        call.enter_domain(game, info),
        call.fight(game, config.combat),
        call.claim_domain(game, info, ledger),
    ]


@pytest.mark.parametrize("stamina,cost", [(39, 40), (160, 60), (None, None)])
async def test_domain_preflight_stops_without_opening_party(monkeypatch, stamina, cost):
    info = {"stamina": stamina, "reward_cost": cost} if stamina is not None else None
    monkeypatch.setattr(farming, "goto_domain", AsyncMock(return_value=info))
    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock())
    monkeypatch.setattr(farming, "enter_domain", AsyncMock())
    target = FarmTarget(category="character_exp", target_name="合订本")
    run = farming.domain_round(SimpleNamespace(), target, RoutineConfig(), StaminaLedger(160, 0))
    if cost == 60:
        with pytest.raises(TaskError, match="40 体力"):
            await run
    else:
        assert await run is None
    automatic_combat.prepare.assert_not_awaited()
    farming.enter_domain.assert_not_awaited()


async def test_arachne_ocr_map_panel():
    hits = [
        TextHit("永不谢幕的阿拉克湿", 0.935, 0.88, 0.09, 0.15, 0.03),
        TextHit("收取奖励消耗", 0.97, 0.8, 0.34, 0.11, 0.03),
        TextHit("×60", 0.97, 0.96, 0.34, 0.04, 0.03),
        TextHit("永不谢幕的阿拉克湿", 0.948, 0.81, 0.65, 0.15, 0.03),
        TextHit("传送", 0.999, 0.85, 0.89, 0.04, 0.03),
    ]
    game = SimpleNamespace(texts=AsyncMock(return_value=hits))
    evidence = {}
    assert await navigation.wait_teleport(game, ARACHNE, panel_evidence=evidence) == hits[-1]
    assert evidence["target_name"] == ARACHNE and evidence["reward_cost"] == 60
    assert not navigation.matches_target(ARACHNE, "永不谢幕的阿拉克温")
    game.texts.assert_awaited_once()


@pytest.mark.parametrize("automatic", [True, False])
async def test_exhausted_weekly_continues_with_remaining_budget(monkeypatch, automatic, mock_opening_heal):
    zero = {"value": 0, "observed_at": time.time()}
    ctx = SimpleNamespace(account_state={"weekly_remaining": zero}, log=Mock())
    game = SimpleNamespace(ctx=ctx)
    order = []

    async def claim(game, target, config, ledger):
        order.append((target.category, ledger.planned_portions))
        cost = 60 if target.category == "hunter" else 40
        ledger.confirm(200, 200 - cost, cost, reward_seen=True)
        return {"portions": 1}

    fight = AsyncMock()
    monkeypatch.setattr(weekly, "weekly_round", fight)
    monkeypatch.setattr(hunter, "hunter_round", claim)
    monkeypatch.setattr(farming, "domain_round", claim)
    config = RoutineConfig(
        auto_weekly_first=automatic,
        prefer_game_cultivation=False,
        stamina_budget=120 if automatic else 140,
        weekly={"targets": [ARACHNE], "max_rewards": 3},
        default_targets=[FarmTarget(category="hunter", target_name="囿巢鸟")],
        clear_remaining=True,
        remaining_target=FarmTarget(category="coins", target_name="硬币记"),
    )
    result = await checklist_stamina(game, config)
    fight.assert_not_awaited()
    mock_opening_heal.assert_awaited_once()
    assert mock_opening_heal.await_args.args[1].category == order[0][0]
    assert result.details["weekly_skipped"][0]["remaining"] == 0
    assert result.details["stamina_spent"] == config.stamina_budget
    assert result.status == "succeeded"
    if automatic:
        assert all(category in farming.NORMAL_DOMAINS for category, _ in order)
        assert [planned for _, planned in order] == [3, 2, 1]
    else:
        plan = preview(config, None, resources=ctx.account_state)
        assert [row["planned_portions"] for row in plan["items"]] == [0, 1]
        assert result.details["planned_count"] == result.details["completed_count"] == 1
        assert result.details["weekly_skipped"][0]["skipped_portions"] == 3
        assert order == [("hunter", 1), ("coins", 0), ("coins", 0)]
