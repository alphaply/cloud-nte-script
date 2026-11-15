from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import cultivation, farming, runner
from cloud_nte.game.cultivation import CultivationRead, source_target
from cloud_nte.game.visual import TextHit
from cloud_nte.routine import FarmTarget, RoutineConfig

WEEKLY = FarmTarget(category="weekly", target_name="贵腐巢母")
NORMAL = FarmTarget(category="ability", target_name="小心鸽子")
CONSOLE = FarmTarget(category="console", target_name="钟表把戏")
RECOMMENDED = {
    "set_name": "失落光芒",
    "target": CONSOLE.model_dump(),
    "acquisition_text": ["开启材料自选箱", "兔子洞·钟表把戏"],
}


@pytest.fixture
def setup(monkeypatch):
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock(), emit=Mock()))
    read = AsyncMock(return_value=CultivationRead("configured", [WEEKLY]))
    allowance = AsyncMock(return_value=0)
    recommendation = AsyncMock(return_value=RECOMMENDED)
    attempts = []

    async def run(game, target, config, ledger, remaining=None):
        attempts.append(target.category)
        cost = 60 if target.category == "weekly" else 40
        if not ledger.affordable(360 - ledger.spent, cost):
            return None
        ledger.confirm(360 - ledger.spent, 360 - ledger.spent - cost, cost, reward_seen=True)
        result = {"target_name": target.target_name, "cost": cost, "reward_verified": True}
        if remaining is not None:
            ledger.weekly_claims += 1
            result["remaining"] = remaining - 1
        return result

    monkeypatch.setattr(farming, "read_cultivation", read)
    monkeypatch.setattr(farming, "read_allowance", allowance)
    monkeypatch.setattr(farming, "read_recommended_console", recommendation)
    monkeypatch.setattr(farming, "domain_round", run)
    monkeypatch.setattr(farming, "weekly_round", run)
    return SimpleNamespace(
        game=game, read=read, allowance=allowance, recommendation=recommendation, attempts=attempts
    )


async def test_weekly_zero_farms_live_recommendation_with_shared_budget(setup):
    result = await farming.stamina(setup.game, RoutineConfig(stamina_budget=80))
    assert setup.attempts == ["console", "console"]
    assert result.status == "succeeded" and result.details["stamina_spent"] == 80
    assert result.details["recommended_consoles"] == [RECOMMENDED]
    assert len(result.details["fallbacks"]) == 1
    assert setup.allowance.await_count == 2


async def test_weekly_refresh_during_run_restores_material_priority(setup):
    setup.allowance.side_effect = [0, 3]
    result = await farming.stamina(setup.game, RoutineConfig(stamina_budget=100))
    assert setup.attempts == ["console", "weekly"]
    assert result.details["stamina_spent"] == 100
    assert result.details["plan"]["targets"][0]["category"] == "weekly"


@pytest.mark.parametrize(
    "read,remaining,maxed,expected",
    [
        (CultivationRead("configured", [WEEKLY]), 3, False, ["weekly"]),
        (CultivationRead("configured", [WEEKLY, NORMAL]), 0, False, ["ability"]),
        (CultivationRead("configured"), 0, False, []),
        (CultivationRead("configured", [WEEKLY], blocked=["未知材料"]), 0, False, []),
        (CultivationRead("configured", [WEEKLY]), 2, True, []),
    ],
)
async def test_console_fallback_requires_only_weekly_and_actual_zero(
    setup, read, remaining, maxed, expected
):
    setup.read.return_value = read
    setup.allowance.return_value = remaining
    config = RoutineConfig(stamina_budget=60 if remaining else 40)
    if maxed:
        farming.run_ledger(setup.game, config).weekly_claims = 3
    await farming.stamina(setup.game, config)
    assert setup.attempts == expected
    setup.recommendation.assert_not_awaited()


async def test_unknown_allowance_does_not_spend_on_any_fallback(setup):
    setup.allowance.side_effect = TaskError("weekly_allowance_unreadable", "unknown")
    with pytest.raises(TaskError, match="unknown"):
        await farming.stamina(setup.game, RoutineConfig())
    assert not setup.attempts
    setup.recommendation.assert_not_awaited()


def test_console_source_uses_visible_variant_and_excludes_item_boxes():
    assert source_target("兔子洞·钟表把戏", "空幕推荐") == CONSOLE
    assert source_target("开启材料自选箱", "空幕推荐") is None
    assert source_target("异象界域「钟表把戏」", "空幕推荐") == CONSOLE


def hit(text, x, y):
    return TextHit(text, 0.99, x, y, 0.1, 0.02)


@pytest.mark.parametrize("transient", [False, True])
async def test_recommended_set_is_read_even_when_inventory_already_has_many(transient):
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.7)),
        tap=AsyncMock(),
        press=AsyncMock(),
        capture_evidence=AsyncMock(),
        texts=AsyncMock(
            return_value=[
                hit("「失落光芒]", 0.52, 0.255),
                hit("「失落光芒」", 0.42, 0.463),
                hit("开启材料自选箱", 0.46, 0.745),
                hit("兔子洞·钟表把戏", 0.46, 0.8),
            ]
        ),
    )
    if transient:
        game.texts.side_effect = [[], game.texts.return_value]
    assert await cultivation.read_recommended_console(game) == RECOMMENDED
    game.press.assert_awaited_once_with("Escape")
    game.tap.assert_awaited_once_with(0.735, 0.737)
    assert all(call.kwargs["fresh"] for call in game.texts.await_args_list)


async def test_unreadable_recommendation_stops_without_guessing_a_set():
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.7)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(),
        texts=AsyncMock(return_value=[]),
    )
    with pytest.raises(TaskError) as failure:
        await cultivation.read_recommended_console(game)
    assert failure.value.code == "cultivation_console_unreadable"


async def test_read_only_plan_inspection_shows_account_weekly_zero_and_recommendation(monkeypatch):
    monkeypatch.setattr(
        runner, "read_cultivation", AsyncMock(return_value=CultivationRead("configured", [WEEKLY]))
    )
    monkeypatch.setattr(runner, "read_allowance", AsyncMock(return_value=0))
    monkeypatch.setattr(runner, "read_recommended_console", AsyncMock(return_value=RECOMMENDED))
    result = await runner.inspect_plan(
        SimpleNamespace(capture_evidence=AsyncMock()), RoutineConfig()
    )
    assert result["weekly_remaining"] == 0
    assert result["recommended_consoles"] == [RECOMMENDED]
    assert result["plan"]["targets"] == [CONSOLE.model_dump()]
    assert result["stamina_spent"] == 0
