import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import farming, hunter, weekly
from cloud_nte.game.modules.stamina.planning import preview
from cloud_nte.game.modules.stamina.task import checklist_stamina
from cloud_nte.planning.routine import FarmTarget, RoutineConfig

ARACHNE = "永不谢幕的阿拉克涅"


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
async def test_exhausted_weekly_continues_with_remaining_budget(monkeypatch, automatic):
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
