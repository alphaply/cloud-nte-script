from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import recovery
from cloud_nte.game.modules.city import city
from cloud_nte.game.modules.stamina import farming, hunter, weekly
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError

DOMAIN = FarmTarget(category="coins", target_name="硬币记")
HUNTER = FarmTarget(category="hunter", target_name="囿巢鸟")
WEEKLY = FarmTarget(category="weekly", target_name="贵腐巢母")


@pytest.fixture
def game():
    return SimpleNamespace(
        guide=AsyncMock(),
        ensure_map=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock(), account_state={}),
    )


@pytest.fixture(params=["legacy", "checklist"])
def run(request, game, monkeypatch):
    events = []
    balance = AsyncMock(return_value=(200, 300))
    allowance = AsyncMock(return_value=3)
    heal = AsyncMock(side_effect=lambda _: events.append("heal") or False)
    monkeypatch.setattr(recovery, "heal_party_at_tower", heal)
    monkeypatch.setattr(farming, "read_stamina", balance)

    async def fight(game, target, config, ledger, remaining=None):
        cost = 40 if target.category == "coins" else 60
        if not ledger.portions(cost):
            return None
        events.append(target.category)
        before = ledger.current_stamina if ledger.current_stamina is not None else 200
        ledger.confirm(before, before - cost, cost, reward_seen=True)
        return {"cost": cost, "remaining": remaining - 1 if remaining else None}

    for module in (farming, weekly):
        monkeypatch.setattr(module, "read_allowance", allowance)
        monkeypatch.setattr(module, "weekly_round", fight)
    for module in (farming, hunter):
        monkeypatch.setattr(module, "hunter_round", fight)
    monkeypatch.setattr(farming, "domain_round", fight)

    async def execute(*targets, **options):
        config = RoutineConfig(
            execution_style=request.param,
            prefer_game_cultivation=False,
            use_weekday_plan=True,
            default_targets=list(targets),
            **options,
        )
        return await farming.stamina(game, config)

    return SimpleNamespace(execute=execute, events=events, balance=balance, allowance=allowance)


@pytest.mark.parametrize("first", [DOMAIN, HUNTER, WEEKLY])
async def test_only_one_opening_attempt_even_if_heal_skipped(run, first):
    await run.execute(first, DOMAIN, HUNTER)
    assert run.events == ["heal", first.category, "coins", "hunter"]
    run.balance.assert_awaited_once()


async def test_tower_waits_for_affordable_target(run):
    run.balance.return_value = (50, 300)
    await run.execute(WEEKLY, DOMAIN, stamina_reserve=10)
    assert run.events == ["heal", "coins"]
    run.balance.assert_awaited_once()


@pytest.mark.parametrize(
    "targets,budget", [([], 200), ([WEEKLY], 200), ([DOMAIN], 0), ([HUNTER], 59)]
)
async def test_no_tower_for_empty_or_exhausted_plan(run, targets, budget):
    run.allowance.return_value = 0
    await run.execute(*targets, stamina_budget=budget)
    assert run.events == []
    run.balance.assert_not_awaited()


async def test_no_tower_when_actual_balance_after_reserve_insufficient(run):
    run.balance.return_value = (49, 300)
    await run.execute(DOMAIN, stamina_reserve=10)
    run.balance.assert_awaited_once()
    assert run.events == []


async def test_hunter_mode_rejected_before_opening_heal(run):
    with pytest.raises(TaskError, match="自动战斗"):
        await run.execute(HUNTER, combat={"mode": "sequence"})
    assert run.events == []
    run.balance.assert_not_awaited()


async def test_no_tower_when_disabled(run):
    await run.execute(DOMAIN, combat={"revive_by_teleport": False})
    assert run.events == ["coins"]
    run.balance.assert_not_awaited()


@pytest.mark.parametrize(
    "owner_error",
    [None, "owner_teleport_missing", "owner_teleport_unconfirmed", "game_page_not_recognized"],
)
async def test_owner_then_nearby_tower(game, monkeypatch, owner_error):
    owner = AsyncMock(side_effect=TaskError(owner_error, "未解锁") if owner_error else None)
    nearby = AsyncMock()
    monkeypatch.setattr(city, "teleport_owner_tower", owner)
    monkeypatch.setattr(recovery, "teleport_nearby_tower", nearby)
    assert await recovery.heal_party_at_tower(game) is True
    owner.assert_awaited_once_with(game)
    assert nearby.await_count == int(bool(owner_error))
    assert "维特海默塔" in game.ctx.log.call_args.args[0]


@pytest.mark.parametrize(
    "code", ["recovery_tower_missing", "owner_teleport_unconfirmed", "game_page_not_recognized"]
)
async def test_missing_towers_only_warn(game, monkeypatch, code):
    monkeypatch.setattr(
        city,
        "teleport_owner_tower",
        AsyncMock(side_effect=TaskError("owner_teleport_missing", "未解锁")),
    )
    monkeypatch.setattr(
        recovery, "teleport_nearby_tower", AsyncMock(side_effect=TaskError(code, "未找到"))
    )
    assert await recovery.heal_party_at_tower(game) is False
    assert game.ctx.emit.call_args.args[0]["level"] == "warning"


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(
    "code",
    ["cancelled", "account_in_use", "video_stalled", "network_offline", "game_page_not_recognized",
     "resource_missing", "resource_unreadable"],
)
async def test_fatal_tower_error_propagates_unchanged(game, monkeypatch, code, fallback):
    error = TaskError(
        code, "停止", status="waiting_login" if code == "game_page_not_recognized" else "failed"
    )
    owner = AsyncMock(
        side_effect=TaskError("owner_teleport_missing", "未解锁") if fallback else error
    )
    nearby = AsyncMock(side_effect=error)
    monkeypatch.setattr(city, "teleport_owner_tower", owner)
    monkeypatch.setattr(recovery, "teleport_nearby_tower", nearby)
    with pytest.raises(TaskError) as caught:
        await recovery.heal_party_at_tower(game)
    assert caught.value is error
    assert nearby.await_count == int(fallback)
