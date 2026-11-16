from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from cloud_nte import tasks
from cloud_nte.db import make_database
from cloud_nte.routine import STEP_LABELS, RoutineConfig, apply_preset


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


@pytest.mark.parametrize("observed", [True, False])
async def test_daily_cloud_signin_requires_official_notice(monkeypatch, observed):
    site = SimpleNamespace(
        open=AsyncMock(),
        require_identity=AsyncMock(),
        ready_balance=AsyncMock(
            return_value={"free_minutes": 90, "award_notice_observed": observed}
        ),
    )
    monkeypatch.setattr(tasks, "CloudSite", lambda _: site)
    ctx = SimpleNamespace(browser=object(), expected_uid="test", log=Mock())
    result = await tasks.time_task(ctx, tasks.TimeParams())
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
    cfg.set_main_option("script_location", str(Path(tasks.__file__).parent / "migrations"))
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
        assert schedules["cloud_time"] == (1, 100)
    engine.dispose()
