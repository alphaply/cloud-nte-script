import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, RoutinePlan, Run, RunEvent, Schedule
from cloud_nte.game.modules.stamina.cultivation import CultivationRead
from cloud_nte.game.modules.stamina.task import checklist_stamina
from cloud_nte.orchestration.progress import recover_progress
from cloud_nte.planning.plans import PlanInput, legacy_modules, migrate_plans, module_config
from cloud_nte.planning.routine import FarmTarget, RoutineConfig


def test_independent_queue_snapshots_and_stale_edits(client, app, account):
    path = f"/api/v1/accounts/{account['id']}/plans"
    default = client.get(path).json()[0]
    draft = client.get(path + "/presets/evening").json()
    draft["timings"] = [
        dict(id="morning", cron="0 6 * * *", timezone="Asia/Shanghai", enabled=True),
        dict(id="evening", cron="0 20 * * *", timezone="Asia/Shanghai", enabled=True),
    ]
    draft["modules"][0]["params"] = {
        "prefer_game_cultivation": False,
        "default_targets": [{"category": "coins", "runs": 5}],
    }
    response = client.post(path, json=draft)
    assert response.status_code == 201, response.text
    plan = response.json()
    queued = []
    for pid in (default["id"], plan["id"], plan["id"]):
        run = client.post(
            "/api/v1/runs",
            json={
                "account_id": account["id"],
                "task_id": "routine_plan",
                "params": {"plan_id": pid},
            },
        )
        assert run.status_code == 202, run.text
        queued.append(run.json())
    draft["expected_revision"] = 1
    draft["name"] = "晚间三次"
    draft["modules"][0]["params"]["default_targets"][0]["runs"] = 3
    assert client.put(path + "/" + plan["id"], json=draft).status_code == 200
    assert client.put(path + "/" + plan["id"], json=draft).status_code == 409
    with app.state.sessions() as db:
        snapshot = db.get(Run, queued[-1]["id"]).config_snapshot
        assert snapshot["plan"]["name"] == "晚间清体力"
        assert snapshot["plan"]["modules"][0]["params"]["default_targets"][0]["runs"] == 5
        schedules = list(db.scalars(select(Schedule).where(Schedule.task_id == "routine_plan")))
        assert len(schedules) == 2
    assert queued[-1]["plan_name"] == "晚间清体力"


def test_plan_ownership_validation_and_schedule_sync(client, account):
    path = f"/api/v1/accounts/{account['id']}/plans"
    draft = client.get(path + "/presets/saturday").json()
    draft["timings"][0]["enabled"] = True
    plan = client.post(path, json=draft).json()
    other = client.post("/api/v1/accounts", json={"name": "other"}).json()
    assert (
        client.post(
            "/api/v1/runs",
            json={
                "account_id": other["id"],
                "task_id": "routine_plan",
                "params": {"plan_id": plan["id"]},
            },
        ).status_code
        == 422
    )
    schedule = next(
        s
        for s in client.get("/api/v1/schedules").json()
        if s["params"].get("plan_id") == plan["id"]
    )
    body = {
        k: schedule[k] for k in ("account_id", "task_id", "params", "cron", "timezone", "enabled")
    }
    body["enabled"] = False
    assert client.put("/api/v1/schedules/" + schedule["id"], json=body).status_code == 200
    updated = next(p for p in client.get(path).json() if p["id"] == plan["id"])
    assert not updated["timings"][0]["enabled"] and updated["revision"] == 2
    assert client.delete("/api/v1/schedules/" + schedule["id"]).status_code == 200
    updated = next(p for p in client.get(path).json() if p["id"] == plan["id"])
    assert updated["timings"] == []
    invalid = deepcopy(draft)
    invalid["modules"][0]["params"] = {"gifts": []}
    assert client.post(path, json=invalid).status_code == 422


def test_weekday_migration_preserves_rest_days_and_weekly_only(app, client, account):
    config = RoutineConfig(
        use_weekday_plan=True,
        weekday_targets={1: [], 2: [FarmTarget(category="coins", target_name="硬币记", runs=5)]},
        default_targets=[FarmTarget(category="coins", runs=2)],
        weekly={"targets": ["周本"]},
    )
    modules = legacy_modules(config, only="stamina")
    assert len(modules) == 7
    assert module_config(config, modules[0]).default_targets == []
    assert module_config(config, modules[1]).default_targets[0].runs == 5
    assert not module_config(config, modules[1]).prefer_game_cultivation
    assert module_config(config, modules[2]).default_targets[0].category == "coins"
    with app.state.sessions.begin() as db:
        a = Account(name="legacy", routine_config=config.model_dump(mode="json"))
        db.add(a)
        db.flush()
        s = Schedule(
            account_id=a.id,
            task_id="weekly_boss",
            cron="0 8 * * mon",
            timezone="Asia/Shanghai",
            enabled=True,
            next_run_at=12345,
        )
        db.add(s)
        db.flush()
        migrate_plans(db)
        p = db.get(RoutinePlan, s.params["plan_id"])
        c = module_config(config, PlanInput.model_validate(p.content).modules[0])
        assert not c.prefer_game_cultivation and c.default_targets == [] and not c.clear_remaining
        assert s.next_run_at == 12345
        before = len(list(db.scalars(select(RoutinePlan))))
        migrate_plans(db)
        assert len(list(db.scalars(select(RoutinePlan)))) == before


@pytest.fixture
def farming_sim(monkeypatch, mock_opening_heal):
    from cloud_nte.game.modules.stamina import cultivation, farming, weekly

    state = SimpleNamespace(stamina=120, remaining=3, cultivation=0, order=[])
    game = SimpleNamespace(ctx=SimpleNamespace(emit=Mock(), log=Mock(), account_state={}))

    async def read(_):
        if state.cultivation:
            return CultivationRead("configured", [FarmTarget(category="ability", target_name="小心鸽子")])
        return CultivationRead("configured")

    async def round_(_, target, config, ledger, remaining=None):
        cost = 60 if target.category == "weekly" else 40
        if not ledger.affordable(state.stamina, cost):
            return None
        before = state.stamina
        state.stamina -= cost
        ledger.confirm(before, state.stamina, cost, reward_seen=True)
        record = dict(
            target_name=target.target_name,
            before=before,
            after=state.stamina,
            cost=cost,
            reward_verified=True,
        )
        ledger.receipts.append(record)
        if target.category == "weekly":
            state.remaining -= 1
            ledger.weekly_claims += 1
            record["remaining"] = state.remaining
        state.order.append(target.target_name)
        if target.target_name == "小心鸽子":
            state.cultivation -= 1
        return record

    monkeypatch.setattr(cultivation, "read_cultivation", AsyncMock(side_effect=read))
    monkeypatch.setattr(
        cultivation,
        "read_recommended_console",
        AsyncMock(return_value={"target": {"category": "console", "target_name": "推荐"}}),
    )
    monkeypatch.setattr(farming, "domain_round", round_)
    monkeypatch.setattr(weekly, "weekly_round", round_)
    allowance = AsyncMock(side_effect=lambda _: state.remaining)
    monkeypatch.setattr(weekly, "read_allowance", allowance)
    return game, state, allowance


async def test_fixed_quota_is_partial_and_next_invocation_uses_own_quota(farming_sim):
    game, state, _ = farming_sim
    morning = RoutineConfig(prefer_game_cultivation=False, default_targets=[FarmTarget(category="coins", target_name="硬币记", runs=5)])
    result = await checklist_stamina(game, morning)
    assert result.status == "partial" and result.details["completed_count"] == 3
    state.stamina = 200
    evening = morning.model_copy(update={"default_targets": [FarmTarget(category="coins", target_name="硬币记", runs=2)]})
    result = await checklist_stamina(game, evening)
    assert result.status == "succeeded" and len(result.details["claims"]) == 2
    assert state.stamina == 120


@pytest.mark.parametrize("remaining,weekly,normal", [(3, 2, 0), (0, 0, 3), (None, 0, 0)])
async def test_priority_weekly_with_partial_stamina(farming_sim, remaining, weekly, normal):
    from cloud_nte.runtime.browser import TaskError

    game, state, allowance = farming_sim
    game.ensure_map = AsyncMock()
    state.stamina, state.remaining = 127, remaining
    if remaining is None:
        allowance.side_effect = TaskError("weekly_allowance_unreadable", "次数未知")
    targets = [FarmTarget(category="weekly", target_name="贵腐巢母", runs=3),
               FarmTarget(category="console", target_name="钟表把戏", runs=4)]
    result = await checklist_stamina(game, RoutineConfig(prefer_game_cultivation=False, default_targets=targets))
    assert state.order == ["贵腐巢母"] * weekly + ["钟表把戏"] * normal
    assert result.details["weekly_decisions"][0]["remaining"] == remaining
    if remaining is None:
        game.ensure_map.assert_awaited_once()
        assert result.details["stop_reason"] == "weekly_allowance_unreadable"


async def test_inquisitor_preview_and_checklist_share_weekly_allowance(farming_sim):
    from cloud_nte.game.modules.stamina.catalog import target_info
    from cloud_nte.game.modules.stamina.planning import preview

    game, state, allowance = farming_sim
    state.stamina, state.remaining = 180, 1
    target = FarmTarget(category="weekly", target_name="审判官", runs=2)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        default_targets=[target, FarmTarget(category="coins", target_name="硬币记")],
    )
    resources = {"stamina": {"value": state.stamina}, "weekly_remaining": {"value": state.remaining}}
    boss, coins = preview(config, None, resources=resources)["items"]
    assert boss["icon"] == target_info(target)["icon"]
    assert boss["materials"] == target_info(target)["materials"]
    assert (boss["planned_portions"], boss["cost"], coins["cost"]) == (1, 60, 40)

    result = await checklist_stamina(game, config)
    allowance.assert_awaited_once_with(game)
    assert state.order == ["审判官", "硬币记"]
    assert state.remaining == 0 and result.details["stamina_spent"] == 100


async def test_cultivation_does_not_inherit_manual_quota_and_then_runs_chain(farming_sim):
    game, state, _ = farming_sim
    state.stamina, state.cultivation = 280, 6
    result = await checklist_stamina(
        game, RoutineConfig(stamina_budget=280, after_cultivation="list", default_targets=[FarmTarget(category="coins", target_name="硬币记", runs=1)])
    )
    assert state.order == ["小心鸽子"] * 6 + ["硬币记"]
    assert result.details["stamina_spent"] == 280


async def test_cultivation_weekly_exhaustion_and_zero_cache(farming_sim, monkeypatch):
    from cloud_nte.game.modules.stamina import cultivation

    game, state, allowance = farming_sim
    state.remaining = 0
    game.ctx.account_state = {"weekly_remaining": {"value": 0, "observed_at": time.time()}}
    monkeypatch.setattr(
        cultivation,
        "read_cultivation",
        AsyncMock(
            return_value=CultivationRead(
                "configured",
                [FarmTarget(category="weekly", target_name="培养周本")],
                [{"name": "周材", "needed": 1}],
            )
        ),
    )
    result = await checklist_stamina(game, RoutineConfig())
    assert state.order == [] and result.details["stop_reason"] == "cultivation_blocked"
    assert "培养缺口目标暂不可刷" in result.message
    allowance.assert_not_awaited()
    game.ctx.account_state["weekly_remaining"]["observed_at"] -= 8 * 86400
    await checklist_stamina(game, RoutineConfig(cultivation_fallback="keep"))
    allowance.assert_awaited_once()  # A dynamic weekly target must refresh a stale allowance.
    fallback_result = await checklist_stamina(
        game,
        RoutineConfig(
            after_cultivation="list",
            default_targets=[FarmTarget(category="coins", target_name="硬币记", runs=1)],
        ),
    )
    assert state.order == ["硬币记"]
    assert fallback_result.details["stamina_spent"] == 40


async def test_cultivation_only_executes_missing_materials(farming_sim):
    game, state, allowance = farming_sim
    state.stamina, state.cultivation = 140, 1
    config = RoutineConfig(
        weekly={"targets": ["周本"], "max_rewards": 1}, cultivation_fallback="keep"
    )
    result = await checklist_stamina(game, config)
    assert state.order == ["小心鸽子"] and result.details["stamina_spent"] == 40
    allowance.assert_not_awaited()


def test_progress_keeps_repeated_partial_modules(app, client, account):
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="routine_plan")
        db.add(run)
        db.flush()
        for identity in ("morning", "evening"):
            db.add(
                RunEvent(
                    run_id=run.id,
                    message="3/5",
                    details={
                        "step": "stamina",
                        "module_id": identity,
                        "status": "partial",
                        "verified": True,
                        "details": {"completed_count": 3, "planned_count": 5},
                    },
                )
            )
        db.flush()
        result = recover_progress(db, run.id, {"status": "interrupted"})
        assert [s["module_id"] for s in result["steps"]] == ["morning", "evening"]


def test_statistics_keep_consumption_and_cultivation_without_balance_cards(app, client, account):
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="routine_plan", status="succeeded")
        db.add(run)
        db.flush()
        for details in (
            {"combat_summary": {"cleared": True, "elapsed_seconds": 12}},
            {"combat_summary": {"cleared": True, "elapsed_seconds": 18}},
            {"combat_summary": {"cleared": False, "elapsed_seconds": 40}},
            {
                "cultivation_snapshot": {
                    "state": "configured",
                    "materials": [{"name": "材料", "owned": 1, "needed": 3}],
                }
            },
        ):
            db.add(
                RunEvent(
                    run_id=run.id,
                    message="record",
                    details={**details, "account_uid": account["expected_uid"]},
                )
            )
    data = client.get(f"/api/v1/accounts/{account['id']}/statistics").json()
    assert "resources" not in data
    assert data["weeks"][0]["combat_count"] == 3
    assert data["weeks"][0]["average_combat_seconds"] == 15
    assert data["cultivation"]["materials"][0]["needed"] == 3


async def test_disabled_diagnostic_screenshot_does_not_capture_or_write(tmp_path):
    from cloud_nte.game.common.visual import VisualGame

    game = SimpleNamespace(
        ctx=SimpleNamespace(diagnostics={"screenshots": False}, artifact_dir=tmp_path),
        frame=AsyncMock(),
    )
    assert await VisualGame.capture_evidence(game, "business_result") is None
    game.frame.assert_not_awaited()
    assert not list(tmp_path.iterdir())


def test_diagnostic_preferences_survive_api_round_trip(client):
    path = "/api/v1/settings/diagnostics"
    defaults = client.get(path).json()
    assert defaults["retention_days"] == 3 and defaults["save_logs"] and not defaults["save_recordings"]
    value = dict(save_logs=False, save_recordings=True, verbose_logs=False, screenshots=False,
                 performance_history=False, retention_days=5, recording_retention_days=3,
                 result_retention_days=30)
    assert client.put(path, json=value).json() == value
    assert client.get(path).json() == value
    # An older client can still change just the settings it understands.
    assert client.put(path, json={"retention_days": 8}).json() == {**value, "retention_days": 8}
    for days in (0, 91):
        assert client.put(path, json={"retention_days": days}).status_code == 422


async def test_chain_and_cleanup_share_the_manual_limit(farming_sim):
    game, state, _ = farming_sim
    state.stamina, state.cultivation = 280, 2
    config = RoutineConfig(
        after_cultivation="list",
        default_targets=[FarmTarget(category="coins", target_name="硬币记", runs=5)],
        manual_stamina_limit=40,
        clear_remaining=True,
    )
    result = await checklist_stamina(game, config)
    assert state.order == ["小心鸽子"] * 2 + ["硬币记"]
    assert result.details["completed_count"] == 1
    assert result.details["stamina_spent"] == 120
    assert result.status == "partial"


def test_verified_overworld_is_available_and_safes_remain_gated(client, account):
    catalog = client.get("/api/v1/modules").json()
    assert next(m for m in catalog["modules"] if m["kind"] == "overworld")["available"]
    response = client.post(
        f"/api/v1/accounts/{account['id']}/plans",
        json={"name": "废弃演训场", "modules": [{"kind": "overworld", "enabled": True}]},
    )
    assert response.status_code == 201, response.text
    response = client.post(f"/api/v1/accounts/{account['id']}/plans",
        json={"name":"保险箱", "modules":[{"kind":"weekly_safes"}]})
    assert response.status_code == 422


def test_heist_is_available_in_stored_plans_and_catalog(client, account):
    from cloud_nte.planning.plans import PlanInput

    legacy = {"route": "C", "fighter_slots": [4, 1], "avoid_method": "g", "max_rounds": 0}
    stored = {"name": "旧清单", "defaults": {"heist": legacy},
              "modules": [{"kind": "heist"}, {"kind": "mail"}]}
    plan = PlanInput.from_stored(stored)
    assert [module.kind for module in plan.modules] == ["heist", "mail"]
    h = plan.defaults.heist
    assert (h.route, h.avoid_method, h.max_rounds) == ("B", "shift", 1)
    assert (h.avoider_slot, h.runner_slot, h.fighter_slots) == (1, 3, [4])
    assert any(m["kind"] == "heist" for m in client.get("/api/v1/modules").json()["modules"])
    assert client.post(f"/api/v1/accounts/{account['id']}/plans", json=stored).is_success


def test_stamina_team_slot_is_optional_per_module(client, account):
    from cloud_nte.planning.plans import ModuleInstance, module_config

    path = f"/api/v1/accounts/{account['id']}/plans"
    modules = [{"kind": "stamina", "params": {"combat_team_slot": slot}} for slot in (5, None)]
    response = client.post(path, json={"name": "日常队号", "modules": modules})
    assert response.status_code == 201, response.text
    saved = next(plan for plan in client.get(path).json() if plan["id"] == response.json()["id"])
    configs = [module_config(saved["defaults"], ModuleInstance.model_validate(row)) for row in saved["modules"]]
    assert [config.combat_team_slot for config in configs] == [5, None]
    for invalid in (0, 7):
        response = client.post(path, json={"name": "错误队号", "modules": [
            {"kind": "stamina", "params": {"combat_team_slot": invalid}}]})
        assert response.status_code == 422


def test_plan_runtime_budget_and_explicit_override(client, account):
    plan = client.post(
        f"/api/v1/accounts/{account['id']}/plans",
        json={"name": "长时间清活力", "timeout_seconds": 7200, "modules": [{"kind": "coffee"}]},
    ).json()
    for override, expected in [({}, 7200), ({"timeout_seconds": 1200}, 1200)]:
        run = client.post(
            "/api/v1/runs",
            json={
                "account_id": account["id"],
                "task_id": "routine_plan",
                "params": {"plan_id": plan["id"], **override},
            },
        )
        assert run.status_code == 202, run.text
        assert run.json()["params"]["timeout_seconds"] == expected


def test_verified_witch_is_available(client, account):
    catalog = client.get("/api/v1/modules").json()
    assert next(m for m in catalog["modules"] if m["kind"] == "witch")["available"]
    response = client.post(
        f"/api/v1/accounts/{account['id']}/plans",
        json={"name": "战前祝福", "modules": [{"kind": "witch"}]},
    )
    assert response.status_code == 201, response.text


def test_plan_save_updates_legacy_schedule_budget(client, app, account):
    path = f"/api/v1/accounts/{account['id']}/plans"
    draft = client.get(path + "/presets/daily").json()
    draft["timeout_seconds"] = 7200
    plan = client.post(path, json=draft).json()
    with app.state.sessions.begin() as db:
        schedule = db.scalar(
            select(Schedule).where(Schedule.params["plan_id"].as_string() == plan["id"])
        )
        schedule.params = {**schedule.params, "timeout_seconds": 600}
    draft.update(expected_revision=plan["revision"], timeout_seconds=5400)
    assert client.put(path + "/" + plan["id"], json=draft).status_code == 200
    schedule = next(
        s
        for s in client.get("/api/v1/schedules").json()
        if s["params"].get("plan_id") == plan["id"]
    )
    assert schedule["params"]["timeout_seconds"] == 5400


@pytest.mark.parametrize(
    "config",
    [
        RoutineConfig(stamina_budget=80, after_cultivation="console"),
        RoutineConfig(stamina_budget=80, after_cultivation="list", default_targets=[]),
    ],
)
async def test_stamina_falls_back_to_recommended_console_when_configured_or_list_empty(
    farming_sim, monkeypatch, config
):
    from cloud_nte.game.modules.stamina import cultivation

    game, state, _ = farming_sim
    state.stamina = 80
    state.cultivation = 0
    rec = AsyncMock(return_value={"set_name": "失落光芒", "target": {"category": "console", "target_name": "钟表把戏"}})
    monkeypatch.setattr(cultivation, "read_recommended_console", rec)
    result = await checklist_stamina(game, config)
    rec.assert_awaited_once()
    assert state.order == ["钟表把戏", "钟表把戏"]
    assert result.details["stamina_spent"] == 80
    assert result.details["phase"] == "console_fallback"
    assert result.details["cultivation_snapshot"]["recommended_console"]["set_name"] == "失落光芒"


@pytest.mark.parametrize("remaining, expected", [(3, [60, 60, 60, 40]), (0, [40] * 6)])
async def test_default_budget_covers_weeklies_then_affordable_domains(farming_sim, remaining, expected):
    game, state, _ = farming_sim
    state.stamina, state.remaining = 360, remaining
    game.ensure_map = AsyncMock()
    config = RoutineConfig(auto_weekly_first=True)
    assert config.stamina_budget == 240
    result = await checklist_stamina(game, config)
    assert [claim["cost"] for claim in result.details["claims"]] == expected
    assert result.details["stamina_spent"] == sum(expected)


@pytest.mark.parametrize("remaining, weekly_runs, normal_runs", [(0, 0, 3), (1, 1, 2), (None, 0, 0)])
async def test_default_stamina_uses_weekly_allowance_before_random_domains(
    farming_sim, remaining, weekly_runs, normal_runs
):
    from cloud_nte.game.modules.stamina.catalog import TARGET_NAMES
    from cloud_nte.runtime.browser import TaskError

    game, state, allowance = farming_sim
    state.stamina, state.remaining = 175, remaining
    game.ensure_map = AsyncMock()
    if remaining is None:
        allowance.side_effect = TaskError("weekly_allowance_unreadable", "未读清")
    config = RoutineConfig(auto_weekly_first=True, manual_stamina_limit=150, stamina_reserve=30)
    result = await checklist_stamina(game, config)
    assert [name in TARGET_NAMES["weekly"] for name in state.order] == [True] * weekly_runs + [False] * normal_runs
    assert state.stamina >= 30
    assert result.details["stamina_spent"] == weekly_runs * 60 + normal_runs * 40
    assert result.verified == (remaining is not None)
    allowance.assert_awaited_once()
