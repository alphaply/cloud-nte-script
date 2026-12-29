"""Registration, schema, API, reporting, runner dispatch & Dev Console tests for anomaly_chess."""

from __future__ import annotations

import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.game.common.results import complete
from cloud_nte.game.inspection import actions as inspection_actions
from cloud_nte.game.inspection.presets import BUILTINS
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.runner import daily_task, execute_steps
from cloud_nte.planning.module_help import HELP, REQUIREMENTS
from cloud_nte.planning.plan_reporting import statistics_summary
from cloud_nte.planning.plans import MODULE_FIELDS, MODULE_LABELS, ModuleInstance, PlanInput
from cloud_nte.planning.routine import RoutineConfig


def test_config_defaults_and_character_resolution():
    cfg = AnomalyChessConfig()
    assert cfg.mode == "regular"
    assert cfg.archetype == "decomposer"
    assert cfg.character == "auto"
    assert cfg.target_character == "分解者"
    assert cfg.rotate_mode == "right_click_mid_drag"

    cotton = AnomalyChessConfig(archetype="cotton_fluff")
    assert cotton.target_character == "棉绒绒"

    explicit = AnomalyChessConfig(archetype="decomposer", character="棉绒绒")
    assert explicit.target_character == "棉绒绒"

    with pytest.raises(Exception):
        AnomalyChessConfig(max_matches=0)
    with pytest.raises(Exception):
        AnomalyChessConfig(rotate_mode="invalid_mode")


def test_routine_plan_and_module_registration():
    routine = RoutineConfig()
    assert isinstance(routine.anomaly_chess, AnomalyChessConfig)
    assert MODULE_LABELS["anomaly_chess"] == "异象竞逐"
    assert MODULE_FIELDS["anomaly_chess"] == {"anomaly_chess"}
    assert "anomaly_chess" in HELP
    assert "anomaly_chess" in REQUIREMENTS

    inst = ModuleInstance(
        kind="anomaly_chess",
        params={
            "anomaly_chess": {
                "mode": "challenge",
                "archetype": "cotton_fluff",
                "rotate_mode": "click_rotate_button",
            }
        },
    )
    plan = PlanInput(name="异象竞逐测试", modules=[inst])
    dumped = plan.model_dump(mode="json")
    restored = PlanInput.from_stored(dumped)
    assert restored.modules[0].kind == "anomaly_chess"
    assert restored.modules[0].params["anomaly_chess"]["archetype"] == "cotton_fluff"

    with pytest.raises(ValueError, match="不适用的参数"):
        ModuleInstance(kind="anomaly_chess", params={"gifts": []})


def test_api_modules_endpoint_exposes_anomaly_chess(client, monkeypatch):
    monkeypatch.setattr("cloud_nte.planning.plans.time", SimpleNamespace(time=lambda: DEADLINE - 1))
    resp = client.get("/api/v1/modules")
    assert resp.status_code == 200
    payload = resp.json()
    by_kind = {item["kind"]: item for item in payload["modules"]}
    assert "anomaly_chess" in by_kind
    entry = by_kind["anomaly_chess"]
    assert entry["name"] == "异象竞逐"
    assert entry["expires_at"] == "2027-01-28T05:59:59+08:00"
    assert by_kind["mail"]["expires_at"] is None
    assert entry["fields"] == ["anomaly_chess"]
    assert entry["available"] is True
    assert entry["help"]["summary"]
    assert entry["requirement"]
    assert payload["defaults"]["anomaly_chess"]["archetype"] == "decomposer"


def test_plan_reporting_aggregates_anomaly_chess_metrics(app, account):
    now = time.time()
    with app.state.sessions.begin() as db:
        run = Run(
            account_id=account["id"],
            task_id="routine_plan",
            status="succeeded",
            created_at=now,
        )
        db.add(run)
        db.flush()
        db.add_all(
            RunEvent(
                run_id=run.id,
                created_at=now,
                level="info",
                message="异象竞逐完成",
                details={
                    "recorded_at": now,
                    "index": index,
                    "step": "anomaly_chess",
                    "module_id": f"mod_ac_{index}",
                    "status": "succeeded",
                    "verified": True,
                    "details": {
                        "matches": 2,
                        "wins": 11,
                        "rounds": 14,
                        "stage_reached": stage,
                    },
                },
            )
            for index, stage in enumerate((7, 9, 6), start=1)
        )
    with app.state.sessions() as db:
        from cloud_nte.core.models import Account

        acc = db.get(Account, account["id"])
        summary = statistics_summary(db, acc)
    today_record = next(
        day
        for week in summary["weeks"]
        for day in week["days"]
        if day["game_date"] == summary["game_date"]
    )
    ac_stats = today_record["modules"]["anomaly_chess"]
    assert ac_stats["name"] == "异象竞逐"
    assert ac_stats["outcomes"]["succeeded"] == 3
    assert ac_stats["confirmed"] == {
        "matches": 6,
        "wins": 33,
        "rounds": 42,
        "stage_reached": 9,
    }


def test_inspection_actions_and_presets_registered():
    for action_name in (
        "reload_anomaly_chess",
        "anomaly_chess_observe",
        "anomaly_chess_enter",
        "anomaly_chess_step",
    ):
        assert action_name in inspection_actions.HANDLERS

    assert "异象竞逐" in BUILTINS
    preset_actions = {
        step["name"]
        for _, steps in BUILTINS["异象竞逐"]
        for step in steps
        if isinstance(step, dict) and "name" in step
    }
    assert {
        "reload_anomaly_chess",
        "anomaly_chess_observe",
        "anomaly_chess_enter",
        "anomaly_chess_step",
    }.issubset(preset_actions)


@pytest.mark.asyncio
async def test_runner_execute_steps_dispatches_anomaly_chess(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: DEADLINE - 0.01)
    import cloud_nte.game.modules.anomaly_chess.task as ac_task

    mock_run = AsyncMock(
        return_value=complete("ok", matches=1, wins=5, rounds=6, stage_reached=6)
    )
    monkeypatch.setattr(ac_task, "anomaly_chess", mock_run)

    events = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=events.append, log=lambda *_: None, account_state={}),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ensure_map=AsyncMock(),
    )
    cfg = RoutineConfig()
    out = await execute_steps(game, cfg, ["anomaly_chess"])
    assert out["status"] == "succeeded"
    assert out["steps"][0]["step"] == "anomaly_chess"
    assert out["steps"][0]["details"]["matches"] == 1
    mock_run.assert_awaited_once()


DEADLINE = datetime.fromisoformat("2027-01-28T05:59:59+08:00").timestamp()


@pytest.mark.parametrize("offset", [-1, 0, 1])
async def test_expiry_rechecked_on_saved_plan_before_cloud_session(monkeypatch, offset):
    plan = PlanInput(name="到期测试", modules=[ModuleInstance(kind="anomaly_chess")])
    events = []
    ctx = SimpleNamespace(plan_config=plan.model_dump(mode="json"), emit=events.append)
    open_cloud = AsyncMock(return_value={"status": "succeeded"})
    monkeypatch.setattr("cloud_nte.game.runner.run_game", open_cloud)
    monkeypatch.setattr(time, "time", lambda: DEADLINE + offset)
    result = await daily_task(ctx, None)
    if offset < 0:
        open_cloud.assert_awaited_once()
    else:
        open_cloud.assert_not_awaited()
        assert result["status"] == "skipped"
        assert result["steps"][0]["verified"]
        assert "活动已结束" in result["message"]
        assert events[-1]["details"]["details"]["reason"] == "activity_expired"


async def test_expired_activity_in_mixed_plan_skips_without_inputs(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: DEADLINE)
    events = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=events.append, log=lambda *_: None, account_state={}),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ensure_map=AsyncMock(),
    )
    mail = AsyncMock(return_value=complete("ok"))
    monkeypatch.setattr("cloud_nte.game.runner.daily.mail", mail)
    chess = AsyncMock()
    monkeypatch.setattr("cloud_nte.game.modules.anomaly_chess.task.anomaly_chess", chess)
    result = await execute_steps(game, RoutineConfig(), ["anomaly_chess", "mail"])
    assert [s["status"] for s in result["steps"]] == ["skipped", "succeeded"]
    assert result["steps"][0]["elapsed_seconds"] == 0
    mail.assert_awaited_once()
    chess.assert_not_awaited()


def test_expired_activity_cannot_be_enqueued_or_added_to_plans(client, account, monkeypatch):
    from cloud_nte.planning.plans import MODULE_EXPIRY

    monkeypatch.setitem(MODULE_EXPIRY, "anomaly_chess", datetime.fromisoformat("2020-01-01T06:00+08:00"))
    entry = next(m for m in client.get("/api/v1/modules").json()["modules"]
                 if m["kind"] == "anomaly_chess")
    assert not entry["available"] and "活动已结束" in entry["notice"]
    modules = [{"kind": "anomaly_chess"}]
    request = {"account_id": account["id"], "task_id": "routine_plan", "params": {"modules": modules}}
    response = client.post("/api/v1/runs", json=request)
    assert response.status_code == 422 and "活动已结束" in response.text
    path = f"/api/v1/accounts/{account['id']}/plans"
    assert client.post(path, json={"name": "test", "modules": modules}).status_code == 422


def test_week_plan_retains_expired_rows_but_cannot_add_or_reschedule(client, account, monkeypatch):
    from cloud_nte.planning.plans import MODULE_EXPIRY

    path = f"/api/v1/accounts/{account['id']}/week-plan"

    def edit():
        week = client.get(path).json()
        return {key: week[key] for key in ("timezone", "revision", "slots", "module_defaults")}

    monkeypatch.setitem(MODULE_EXPIRY, "anomaly_chess", datetime.fromisoformat("2100-01-01T06:00+08:00"))
    draft = edit()
    draft["slots"] = [dict(id="c" * 32, name="活动", weekday=1, time="13:00", automatic=True,
                           defaults=client.get(path).json()["base"], modules=[{"kind": "anomaly_chess"}])]
    assert client.put(path, json=draft).status_code == 200
    monkeypatch.setitem(MODULE_EXPIRY, "anomaly_chess", datetime.fromisoformat("2020-01-01T06:00+08:00"))
    draft = edit()
    draft["slots"][0]["modules"].append({"kind": "mail"})
    assert client.put(path, json=draft).status_code == 200
    draft = edit()
    draft["slots"][0]["weekday"] = 2
    assert client.put(path, json=draft).status_code == 422
    draft["slots"][0]["modules"].pop(0)
    assert client.put(path, json=draft).status_code == 200


def test_expired_saved_plan_rejects_manual_run_and_legacy_reschedule(client, account, monkeypatch):
    from cloud_nte.planning.plans import MODULE_EXPIRY

    path = f"/api/v1/accounts/{account['id']}/plans"
    monkeypatch.setitem(MODULE_EXPIRY, "anomaly_chess", datetime.fromisoformat("2100-01-01T06:00+08:00"))
    plan = client.post(path, json={
        "name": "限时", "modules": [{"kind": "anomaly_chess"}],
        "timings": [{"enabled": True, "cron": "0 7 * * *"}],
    }).json()
    schedule = next(s for s in client.get("/api/v1/schedules").json() if s["params"].get("plan_id") == plan["id"])
    body = {k: schedule[k] for k in ("account_id", "task_id", "params", "cron", "timezone", "enabled")}
    monkeypatch.setitem(MODULE_EXPIRY, "anomaly_chess", datetime.fromisoformat("2020-01-01T06:00+08:00"))
    response = client.post("/api/v1/runs", json={
        "account_id": account["id"], "task_id": "routine_plan", "params": {"plan_id": plan["id"]},
    })
    assert response.status_code == 422 and "活动已结束" in response.text
    endpoint = "/api/v1/schedules/" + schedule["id"]
    assert client.put(endpoint, json={**body, "cron": "0 8 * * *"}).status_code == 422
    assert client.put(endpoint, json={**body, "enabled": False}).status_code == 200
