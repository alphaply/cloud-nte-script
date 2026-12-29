from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from cloud_nte.core.db import make_database
from cloud_nte.orchestration import browser_tasks, tasks
from cloud_nte.planning.routine import STEP_LABELS, RoutineConfig, apply_preset


def test_retired_rewards_are_removed_from_old_backups_and_presets():
    config = RoutineConfig(steps=["mail", "battle_pass", "activity_rewards"])
    assert config.steps == ["mail", "activity_rewards"]
    assert "battle_pass" not in STEP_LABELS
    for preset in ("daily", "rewards_only", "balanced_week"):
        assert "battle_pass" not in apply_preset(config, preset).steps


@pytest.mark.parametrize("task", ["account_status", "cultivation_plan", "browser_probe"])
def test_reading_and_probe_tasks_stay_manual(client, account, task):
    body = {"account_id": account["id"], "task_id": task}
    assert client.post("/api/v1/schedules", json=body).status_code == 422
    assert client.post("/api/v1/runs", json=body).status_code == 202


def test_new_schedules_allow_only_daily_city_and_cloud_time(client, account):
    allowed = {"daily_routine", "city_vitality"}
    for task in client.get("/api/v1/tasks").json():
        body = {"account_id": account["id"], "task_id": task["id"]}
        response = client.post("/api/v1/schedules", json=body)
        assert response.status_code == (201 if task["id"] in allowed else 422)
    schedules = client.get("/api/v1/schedules").json()
    assert {item["task_id"] for item in schedules} == allowed
    assert all(item["enabled"] is False for item in schedules)


@pytest.mark.parametrize("task", ["weekly_boss", "stamina_farm"])
def test_existing_legacy_schedule_can_keep_task_but_cannot_change_to_other_legacy_task(
    client, account, app, task
):
    from cloud_nte.core.models import Schedule

    with app.state.sessions.begin() as db:
        old = Schedule(
            account_id=account["id"], task_id=task, cron="0 9 * * *", timezone="Asia/Shanghai"
        )
        db.add(old)
        db.flush()
        schedule_id = old.id
    path = f"/api/v1/schedules/{schedule_id}"
    body = {
        "account_id": account["id"],
        "task_id": task,
        "cron": "30 7 * * mon",
        "enabled": True,
    }
    updated = client.put(path, json=body)
    assert updated.status_code == 200
    assert updated.json()["task_id"] == task and updated.json()["next_run_at"] is not None
    other = "weekly_boss" if task == "stamina_farm" else "stamina_farm"
    for rejected in (other, "account_status", "browser_probe"):
        assert client.put(path, json={**body, "task_id": rejected}).status_code == 422
    assert client.get("/api/v1/schedules").json()[0]["task_id"] == task
    assert client.put(path, json={**body, "task_id": "daily_routine"}).status_code == 200
    # Once converted to a current business task, this is no longer an old-task exception.
    assert client.put(path, json=body).status_code == 422


@pytest.mark.parametrize("observed", [True, False])
async def test_daily_cloud_signin_requires_official_notice(monkeypatch, observed):
    site = SimpleNamespace(
        open=AsyncMock(),
        require_identity=AsyncMock(),
        ready_balance=AsyncMock(
            return_value={"free_minutes": 90, "award_notice_observed": observed}
        ),
    )
    monkeypatch.setattr(browser_tasks, "CloudSite", lambda _: site)
    ctx = SimpleNamespace(browser=object(), expected_uid="test", log=Mock())
    result = await browser_tasks.time_task(ctx, browser_tasks.TimeParams())
    assert result["claim_verified"] is observed
    assert result["status"] == ("succeeded" if observed else "skipped")
    # A large existing balance is not proof of today's grant.
    site.require_identity.assert_awaited_once_with("test")


def test_upgrade_retires_step_and_disables_reads_without_rewriting_other_data(tmp_path):
    import json
    from pathlib import Path

    url = "sqlite:///" + (tmp_path / "legacy.db").as_posix()
    engine = create_engine(url)
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(tasks.__file__).resolve().parents[1] / "migrations"))
    routine = {"steps": ["mail", "battle_pass", "activity_rewards"], "stamina_reserve": 120}
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0003")
        connection.execute(
            text(
                "INSERT INTO accounts(id,name,enabled,auth_status,created_at,routine_config) VALUES ('a','a',1,'ready',1,:config)"
            ),
            {"config": json.dumps(routine)},
        )
        for task in (
            "account_status",
            "cultivation_plan",
            "browser_probe",
            "cloud_time",
            "daily_routine",
        ):
            connection.execute(
                text(
                    "INSERT INTO schedules VALUES (:id,'a',:id,'{}','0 9 * * *','Asia/Shanghai',1,100,1)"
                ),
                {"id": task},
            )
    engine.dispose()
    engine, _ = make_database(url)
    with engine.connect() as connection:
        saved = json.loads(connection.scalar(text("SELECT routine_config FROM accounts")))
        assert saved == {**routine, "steps": ["mail", "activity_rewards"]}
        schedules = {
            task: (enabled, due)
            for task, enabled, due in connection.execute(
                text("SELECT task_id,enabled,next_run_at FROM schedules")
            )
        }
        assert schedules["account_status"] == (0, None)
        assert schedules["cultivation_plan"] == (0, None)
        assert schedules["browser_probe"] == (0, None)
        assert schedules["daily_routine"] == (1, 100)
        assert schedules["cloud_time"] == (0, None)
    engine.dispose()
