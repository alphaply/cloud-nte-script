from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import cultivation, farming
from cloud_nte.game.modules.stamina.cultivation import CultivationRead, source_target
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError

WEEKLY = FarmTarget(category="weekly", target_name="贵腐巢母")
NORMAL = FarmTarget(category="ability", target_name="小心鸽子")
CONSOLE = FarmTarget(category="console", target_name="钟表把戏")
RECOMMENDED = {
    "set_name": "失落光芒",
    "target": CONSOLE.model_dump(),
    "acquisition_text": ["开启材料自选箱", "兔子洞·钟表把戏"],
}


@pytest.fixture
def setup(monkeypatch, mock_opening_heal):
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
    monkeypatch.setattr(cultivation, "read_recommended_console", recommendation)
    monkeypatch.setattr(farming, "domain_round", run)
    monkeypatch.setattr(farming, "weekly_round", run)
    return SimpleNamespace(
        game=game, read=read, allowance=allowance, recommendation=recommendation, attempts=attempts
    )


async def test_weekly_zero_leaves_other_materials_untouched(setup):
    result = await farming.stamina(setup.game, RoutineConfig(stamina_budget=80))
    assert not setup.attempts and result.details["stamina_spent"] == 0
    assert not result.details["fallbacks"]
    setup.recommendation.assert_not_awaited()


async def test_new_run_checks_refreshed_allowance(setup):
    setup.allowance.side_effect = [0, 3]
    config = RoutineConfig(stamina_budget=60)
    await farming.stamina(setup.game, config)
    result = await farming.stamina(setup.game, config)
    assert setup.attempts == ["weekly"]
    assert result.details["stamina_spent"] == 60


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
    setup.game.ensure_map = AsyncMock()
    result = await farming.stamina(setup.game, RoutineConfig())
    assert result.status == "skipped" and result.details["stop_reason"] == "weekly_allowance_unreadable"
    setup.game.ensure_map.assert_awaited_once()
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


async def test_single_confirmed_title_with_explicit_console_route_is_accepted():
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.7)),
        tap=AsyncMock(),
        press=AsyncMock(),
        capture_evidence=AsyncMock(),
        texts=AsyncMock(
            return_value=[
                hit("「失落光芒」", 0.42, 0.463),
                hit("兔子洞·钟表把戏", 0.46, 0.8),
            ]
        ),
    )
    assert await cultivation.read_recommended_console(game) == {
        "set_name": "失落光芒",
        "target": CONSOLE.model_dump(),
        "acquisition_text": ["兔子洞·钟表把戏"],
    }


async def test_conflicting_titles_still_reject_and_capture_required_screenshot():
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.7)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(return_value="run_console_fail.png"),
        texts=AsyncMock(
            return_value=[
                hit("「失落光芒」", 0.52, 0.255),
                hit("「另一套装」", 0.42, 0.463),
                hit("兔子洞·钟表把戏", 0.46, 0.8),
            ]
        ),
    )
    with pytest.raises(TaskError) as failure:
        await cultivation.read_recommended_console(game)
    assert failure.value.code == "cultivation_console_unreadable"
    assert failure.value.details["screenshot"] == "run_console_fail.png"
    game.capture_evidence.assert_awaited_once_with("cultivation_console_unreadable", required=True)


async def test_unreadable_recommendation_stops_without_guessing_a_set():
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.7)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(return_value="run_empty.png"),
        texts=AsyncMock(return_value=[]),
    )
    with pytest.raises(TaskError) as failure:
        await cultivation.read_recommended_console(game)
    assert failure.value.code == "cultivation_console_unreadable"
    game.capture_evidence.assert_awaited_once_with("cultivation_console_unreadable", required=True)


async def test_checklist_reports_warning_and_summary_when_console_unreadable_after_weekly(
    monkeypatch, mock_opening_heal,
):
    from cloud_nte.game.modules.stamina import weekly
    from cloud_nte.game.modules.stamina.task import checklist_stamina

    events = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=events.append, log=Mock(), account_state={}),
        capture_evidence=AsyncMock(return_value="run_console_fail.png"),
    )
    reads = iter([CultivationRead("configured", [WEEKLY]), CultivationRead("configured")])
    monkeypatch.setattr(cultivation, "read_cultivation", AsyncMock(side_effect=lambda _: next(reads)))
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=3))

    async def fake_weekly(_game, target, config, ledger, remaining):
        ledger.confirm(240, 180, 60, reward_seen=True)
        ledger.weekly_claims += 1
        return {"target_name": target.target_name, "cost": 60, "remaining": remaining - 1}

    monkeypatch.setattr(weekly, "weekly_round", fake_weekly)
    monkeypatch.setattr(
        cultivation,
        "read_recommended_console",
        AsyncMock(
            side_effect=TaskError(
                "cultivation_console_unreadable",
                "未确认培养页推荐空幕及获取途径，停止清体力",
                details={"screenshot": "run_console_fail.png"},
            )
        ),
    )
    result = await checklist_stamina(
        game, RoutineConfig(stamina_budget=240, after_cultivation="console")
    )
    assert result.details["stop_reason"] == "cultivation_console_unreadable"
    assert "未读到培养计划推荐空幕" in result.message
    warnings = [e for e in events if e.get("level") == "warning"]
    assert warnings and warnings[0]["details"]["screenshot"] == "run_console_fail.png"


async def test_collapsed_materials_console_row_uses_observed_heading_y():
    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(
            side_effect=[
                hit("培养所需材料", 0.422, 0.227),
                hit("空幕推荐", 0.430, 0.525),
                hit("获取途径", 0.40, 0.56),
                hit("培养所需材料", 0.422, 0.227),
            ]
        ),
        tap=AsyncMock(),
        press=AsyncMock(),
        capture_evidence=AsyncMock(),
        texts=AsyncMock(
            return_value=[
                hit("「失落光芒」", 0.52, 0.255),
                hit("「失落光芒」", 0.42, 0.463),
                hit("开启材料自选箱", 0.46, 0.745),
                hit("兔子洞·钟表把戏", 0.46, 0.8),
            ]
        ),
    )
    assert await cultivation.read_recommended_console(game) == RECOMMENDED
    game.tap.assert_awaited_once_with(0.735, 0.525)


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
