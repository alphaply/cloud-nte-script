from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.modules.stamina import farming
from cloud_nte.game.modules.stamina.cultivation import CultivationRead
from cloud_nte.planning.routine import FarmTarget, RoutineConfig


async def test_unconfigured_gifts_skip_before_starting_browser_game(monkeypatch):
    from cloud_nte.game import runner

    start = AsyncMock()
    monkeypatch.setattr(runner, "run_game", start)
    ctx = SimpleNamespace(plan_config={"name": "赠礼试跑", "modules": [{"kind": "gifts"}]}, emit=Mock())
    result = await runner.daily_task(ctx, object())
    assert result["status"] == "skipped"
    assert result["steps"][0]["message"] == "未配置赠礼目标，按配置跳过"
    start.assert_not_awaited()


@pytest.fixture
def simulation(monkeypatch, mock_opening_heal):
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock(), emit=Mock()))
    events = []
    state = SimpleNamespace(stamina=220, remaining=3)

    async def read_cultivation(game):
        events.append("read_cultivation")
        return CultivationRead("empty")

    async def allowance(game):
        return state.remaining

    async def round_(game, target, config, ledger, remaining=None):
        cost = 60 if target.category == "weekly" else 40
        events.append(target.target_name)
        if not ledger.affordable(state.stamina, cost):
            return None
        before = state.stamina
        state.stamina -= cost
        ledger.confirm(before, state.stamina, cost, reward_seen=True)
        receipt = {"target_name": target.target_name, "cost": cost, "reward_verified": True}
        if target.category == "weekly":
            ledger.weekly_claims += 1
            state.remaining -= 1
            receipt["remaining"] = state.remaining
        ledger.receipts.append(receipt)
        return receipt

    cultivation = AsyncMock(side_effect=read_cultivation)
    monkeypatch.setattr(farming, "read_cultivation", cultivation)
    monkeypatch.setattr(farming, "read_allowance", allowance)
    monkeypatch.setattr(farming, "weekly_round", round_)
    monkeypatch.setattr(farming, "domain_round", round_)
    return SimpleNamespace(game=game, events=events, state=state, cultivation=cultivation)


async def test_regular_weeklies_precede_cultivation_and_share_budget(simulation):
    config = RoutineConfig(
        after_cultivation="list",
        weekly={"targets": ["周本"], "max_rewards": 2},
        default_targets=[FarmTarget(target_name="默认")],
        stamina_budget=160,
    )
    result = await farming.stamina(simulation.game, config)
    assert simulation.events == ["周本", "周本", "read_cultivation", "默认"]
    assert result.details["stamina_spent"] == 160


async def test_regular_default_auto_rounds_use_live_stamina_and_reserve_without_changing_config(
    simulation,
):
    simulation.state.stamina = 150
    config = RoutineConfig(
        prefer_game_cultivation=False,
        default_targets=[FarmTarget(target_name="默认", runs=1)],
        stamina_budget=200,
        stamina_reserve=50,
    )
    result = await farming.stamina(simulation.game, config)
    assert len(result.details["claims"]) == 2 and simulation.state.stamina == 70
    assert result.details["plan"]["automatic_runs"]
    assert config.default_targets[0].runs == 1


@pytest.mark.parametrize("remaining", [0, 1])
async def test_regular_weekly_quota_exhaustion_continues_to_default(simulation, remaining):
    simulation.state.remaining = remaining
    config = RoutineConfig(
        prefer_game_cultivation=False,
        weekly={"targets": ["周本"]},
        default_targets=[FarmTarget(target_name="默认")],
        stamina_budget=60 * remaining + 40,
    )
    result = await farming.stamina(simulation.game, config)
    assert simulation.events == ["周本"] * remaining + ["默认"]
    assert result.details["weekly_skipped"][0]["remaining"] == 0


async def test_weekly_unaffordable_still_allows_cheaper_default(simulation):
    simulation.state.stamina = 40
    config = RoutineConfig(
        prefer_game_cultivation=False,
        weekly={"targets": ["周本"]},
        default_targets=[FarmTarget(target_name="默认")],
        stamina_budget=40,
    )
    result = await farming.stamina(simulation.game, config)
    assert simulation.events == ["周本", "默认"]
    assert result.details["stamina_spent"] == 40
    assert result.details["budget_skipped"][0]["target_name"] == "周本"


async def test_completed_cultivation_after_independent_weekly_does_not_farm_default(simulation):
    simulation.cultivation.side_effect = None
    simulation.cultivation.return_value = CultivationRead("configured")
    config = RoutineConfig(
        weekly={"targets": ["周本"], "max_rewards": 1},
        default_targets=[FarmTarget(target_name="默认")],
    )
    result = await farming.stamina(simulation.game, config)
    assert simulation.events == ["周本"] and result.details["stamina_spent"] == 60


async def test_advanced_order_skips_spent_weeklies_and_counts_repeated_targets_separately(
    simulation,
):
    targets = [
        FarmTarget(category="weekly", target_name="周本", runs=2),
        FarmTarget(target_name="经验", runs=2),
        FarmTarget(category="weekly", target_name="周本"),
        FarmTarget(target_name="经验"),
        FarmTarget(category="coins", target_name="钱币"),
    ]
    simulation.state.remaining = 0
    config = RoutineConfig(
        use_weekday_plan=True,
        weekday_targets={day: targets for day in range(1, 8)},
        weekly={"targets": ["常规周本"]},
    )
    result = await farming.stamina(simulation.game, config)
    assert simulation.events == ["经验", "经验", "经验", "钱币"]
    assert len(result.details["claims"]) == 4
    simulation.cultivation.assert_not_awaited()


async def test_advanced_rest_day_does_not_run_regular_weeklies_or_cultivation(simulation):
    config = RoutineConfig(
        use_weekday_plan=True,
        weekday_targets={day: [] for day in range(1, 8)},
        weekly={"targets": ["常规周本"]},
        default_targets=[FarmTarget(target_name="默认")],
    )
    result = await farming.stamina(simulation.game, config)
    assert result.status == "skipped" and simulation.events == []
    simulation.cultivation.assert_not_awaited()
