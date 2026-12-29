"""Per-run watchdog limits never change a saved plan or a retry request."""

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.game.runner import PlanRunParams
from cloud_nte.planning.plans import ModuleInstance, PlanInput, effective_timeout_seconds


def auction(minutes, **kwargs):
    return ModuleInstance(kind="auction", params={"auction": {
        "mode": "dividend", "run_by": "time", "minutes": minutes,
    }}, **kwargs)


def volleyball(minutes, mode="challenge"):
    return ModuleInstance(kind="volleyball", params={"volleyball": {
        "mode": mode, "limit": "minutes", "minutes": minutes,
    }})


@pytest.mark.parametrize("modules,configured,expected", [
    ([], 10, 10),
    ([auction(90)], 120, 120),
    ([auction(91)], 120, 121),
    ([auction(480)], 120, 510),
    ([volleyball(180)], 120, 210),
    ([auction(60), volleyball(45), auction(60)], 120, 195),
    ([auction(150), volleyball(60)], 300, 300),
    ([auction(150, enabled=False), auction(150, weekdays=[2]), volleyball(150, "weekly")], 65, 65),
    ([ModuleInstance(kind="auction", params={"auction": {"minutes": 480}}),
      ModuleInstance(kind="city_vitality", params={"city": {"max_minutes": 240}})], 65, 65),
])
def test_explicit_playtime_goals_only(modules, configured, expected):
    body = PlanInput(name="日常", modules=modules)
    assert body.timeout_seconds == 120 * 60
    assert effective_timeout_seconds(body, configured * 60, weekday=1) == expected * 60


def test_task_uses_overnight_protection_but_keeps_previous_user_settings(client, account):
    settings = "/api/v1/settings/advanced"
    assert client.put(settings, json={"execution": {"default_timeout_minutes": 65}}).is_success
    response = client.post("/api/v1/runs", json={
        "account_id": account["id"], "task_id": "routine_plan",
        "params": {"modules": [auction(480).model_dump()]},
    })
    assert response.status_code == 202, response.text
    state = client.app.state
    with state.sessions.begin() as db:
        run = db.get(Run, response.json()["id"])
        spec = state.controller._worker_spec(db, run, db.get(Account, account["id"]))
        assert spec["effective_timeout_seconds"] == 510 * 60
        assert PlanRunParams.model_validate(spec["params"]).timeout_seconds == 65 * 60
        assert run.config_snapshot["plan"]["timeout_seconds"] == 65 * 60
        db.flush()
        assert any("510 分钟" in e.message for e in db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id)
        ))
    assert client.get(settings).json()["execution"]["default_timeout_minutes"] == 65
