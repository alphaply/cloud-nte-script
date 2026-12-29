import time
from uuid import uuid4

import pytest

from cloud_nte.core.models import Account, RoutinePlan, Run, RunEvent
from cloud_nte.planning.plans import PlanInput

SYSTEM = "/api/v1/settings/advanced"


def account_path(account):
    return "/api/v1/accounts/" + account["id"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"execution": {"timezone": "bad/zone"}},
        {"execution": {"refresh_hour": 24}},
        {"execution": {"default_timeout_minutes": 421}},
        {"execution": {"continue_on_step_failure": "false"}},
        {"combat": {"timeout_seconds": 1}},
        {"combat": {"switch_health_ratio": 0.9}},
        {"stamina": {"hunter_respawn_timeout_seconds": 9}},
        {"stamina": {"weekly_mode": "duo"}},
        {"overworld_v2": {"cruise_coast_sec": 0}},
        {"misc": {"coffee_wait_seconds": 300}},
        {"unknown": {}},
    ],
)
def test_advanced_validation(client, invalid):
    assert client.put(SYSTEM, json=invalid).status_code == 422
    assert client.get(SYSTEM).json()["execution"]["refresh_hour"] == 4


def test_override_precedence_and_isolation(client, account):
    other = client.post("/api/v1/accounts", json={"name": "另一个账号"}).json()
    url = account_path(account) + "/advanced-settings"
    defaults = client.get(SYSTEM).json()
    assert defaults["execution"] == dict(
        default_timeout_minutes=120,
        timezone="Asia/Shanghai",
        refresh_hour=4,
        continue_on_step_failure=False,
    )
    defaults["execution"]["default_timeout_minutes"] = 80
    defaults["combat"]["auto_dodge"] = False
    defaults["stamina"].update(weekly_mode="matchmaking", hunter_respawn_timeout_seconds=44)
    defaults["overworld_v2"]["max_stuck_retries"] = 6
    assert client.put(SYSTEM, json=defaults).is_success
    assert client.put(url, json={"combat": {"mode": "custom"}}).status_code == 422
    response = client.put(
        url,
        json={
            "combat": {"mode": "custom", "values": {"max_retries": 3}},
            "stamina": {"mode": "custom", "values": {"hunter_respawn_timeout_seconds": 55}},
            "misc": {"mode": "custom", "values": {"coffee_wait_seconds": 45}},
        },
    )
    assert response.is_success, response.text
    view = client.get(url).json()
    assert view["global_defaults"] == defaults
    assert view["effective"]["combat"]["auto_dodge"] is False
    assert view["effective"]["combat"]["max_retries"] == 3
    assert view["effective"]["stamina"]["weekly_mode"] == "matchmaking"
    assert client.get(account_path(other) + "/advanced-settings").json()["effective"] == defaults
    result = client.post(
        "/api/v1/runs",
        json={
            "account_id": account["id"],
            "task_id": "routine_plan",
            "params": {
                "modules": [
                    {"kind": "stamina"},
                    {
                        "kind": "stamina",
                        "params": {
                            "weekly": {"weekly_limit": 1},
                            "hunter_respawn_timeout_seconds": 66,
                        },
                    },
                    {"kind": "overworld_v2", "params": {"overworld_v2": {"team_slot": 4}}},
                    {"kind": "coffee"},
                ]
            },
        },
    )
    assert result.is_success, result.text
    with client.app.state.sessions() as db:
        run = db.get(Run, result.json()["id"])
        assert run.params["timeout_seconds"] == 4800
        assert run.config_snapshot["routine"]["combat"]["max_retries"] == 3
        first, second, drive, coffee = [m["params"] for m in run.config_snapshot["plan"]["modules"]]
        assert first["hunter_respawn_timeout_seconds"] == 55
        assert second["hunter_respawn_timeout_seconds"] == 66
        assert second["weekly"]["mode"] == "matchmaking"
        assert second["weekly"]["weekly_limit"] == 1
        assert drive["overworld_v2"]["max_stuck_retries"] == 6
        assert coffee["coffee_wait_seconds"] == 45
    assert client.put(url, json={"stamina": {"mode": "inherit"}}).json()["effective"] == defaults


def test_inheriting_schedule_rebases_and_legacy_document_stays_fixed(client, account):
    path = account_path(account) + "/week-plan"
    week = client.get(path).json()
    slot = uuid4().hex
    draft = {k: week[k] for k in ("revision", "timezone", "module_defaults")}
    draft["slots"] = [
        {
            "id": slot,
            "weekday": 1,
            "automatic": True,
            "time": "09:00",
            "name": "继承",
            "inherit_timeout": True,
            "defaults": week["base"],
            "modules": [
                {"kind": "stamina", "params": week["module_defaults"]["stamina"]},
                {"kind": "coffee", "params": {"coffee_wait_seconds": 47}},
            ],
        }
    ]
    assert client.put(path, json=draft).is_success
    legacy = PlanInput(
        name="历史计划",
        timeout_seconds=1700,
        defaults={"refresh_hour": 7, "combat": {"auto_dodge": False}},
        modules=[{"kind": "mail"}],
    ).model_dump(mode="json")
    legacy.pop("inherit_advanced")
    legacy.pop("inherit_timeout")
    with client.app.state.sessions.begin() as db:
        old = RoutinePlan(account_id=account["id"], content=legacy)
        db.add(old)
        db.flush()
        old_id = old.id
    changed = client.put(
        SYSTEM,
        json={
            "execution": {"timezone": "Asia/Tokyo", "default_timeout_minutes": 90},
            "misc": {"coffee_wait_seconds": 50},
            "stamina": {"hunter_respawn_timeout_seconds": 58},
        },
    )
    assert changed.is_success, changed.text
    week = client.get(path).json()
    assert week["timezone"] == "Asia/Tokyo"
    assert week["slots"][0]["modules"][0]["params"]["hunter_respawn_timeout_seconds"] == 58
    schedule = client.get("/api/v1/schedules").json()[0]
    assert schedule["timezone"] == "Asia/Tokyo"
    assert schedule["params"]["timeout_seconds"] == 5400
    with client.app.state.sessions.begin() as db:
        run = client.app.state.controller.enqueue(
            db, account["id"], "routine_plan", schedule["params"], source="schedule"
        )
        assert run.config_snapshot["routine"]["timezone"] == "Asia/Tokyo"
        assert run.config_snapshot["plan"]["modules"][1]["params"]["coffee_wait_seconds"] == 47
        old = client.app.state.controller.enqueue(
            db, account["id"], "routine_plan", {"plan_id": old_id}
        )
        assert old.params["timeout_seconds"] == 1700
        assert old.config_snapshot["routine"]["refresh_hour"] == 7
        assert not old.config_snapshot["routine"]["combat"]["auto_dodge"]
        assert db.get(RoutinePlan, old_id).content == legacy


def test_old_account_and_shared_access(client, account):
    from tests.test_sharing import share

    with client.app.state.sessions.begin() as db:
        owner = db.get(Account, account["id"])
        owner.routine_config = {"combat": {"timeout_seconds": 444}, "refresh_hour": 5}
    _, shared = share(client, account["id"])
    assert client.put(shared + "/settings/advanced", json={}).status_code == 403
    url = shared + "/accounts/" + account["id"] + "/advanced-settings"
    view = client.get(url).json()
    assert view["effective"]["combat"]["timeout_seconds"] == 444
    assert view["effective"]["execution"]["refresh_hour"] == 5
    assert (
        client.put(url, json={"combat": {"mode": "inherit"}}).json()["effective"]["combat"][
            "timeout_seconds"
        ]
        == 300
    )


def test_stamina_card_preview_and_settlement(client, account):
    now = time.time() - 2
    with client.app.state.sessions.begin() as db:
        run = Run(
            account_id=account["id"],
            task_id="routine_plan",
            status="succeeded",
            finished_at=now,
            result={
                "steps": [
                    {
                        "step": "stamina",
                        "details": {
                            "stamina_after": 159,
                            "stamina_spent": 40,
                            "stamina_capacity": 360,
                            "stamina_observed_at": now,
                        },
                    }
                ]
            },
        )
        db.add(run)
        db.flush()
        run_id = run.id
        db.add(
            RunEvent(
                run_id=run.id,
                message="体力",
                details={
                    "account_uid": account["expected_uid"],
                    "account_observation": {
                        "resource": "stamina",
                        "value": 159,
                        "capacity": 360,
                        "observed_at": now,
                        "source": "test_read",
                    },
                },
            )
        )
    read = client.get("/api/v1/accounts").json()[0]["stamina"]
    assert read["recovery_seconds"] == 201 * 360
    result = client.get("/api/v1/runs/" + run_id).json()["result"]["stamina_summary"]
    assert result["spent"] == 40 and result["full_at"] == read["full_at"]
    preview = client.post(
        account_path(account) + "/stamina-preview",
        json={
            "prefer_game_cultivation": False,
            "default_targets": [{"category": "coins", "target_name": "硬币记", "runs": 3}],
            "stamina_reserve": 50,
        },
    ).json()["estimate"]
    assert preview["spent"] == 80 and preview["remaining"]["value"] == 79


def test_archived_clocks_and_omitted_slot_timeout():
    from cloud_nte.planning.week_plan import WeekArchive, WeekSlot

    slot = dict(id=uuid4().hex, weekday=1, name="旧计划", defaults={"refresh_hour": 8}, modules=[])
    archive = WeekArchive(
        id=uuid4().hex,
        name="旧存档",
        updated_at=0,
        timezone="Asia/Shanghai",
        module_defaults={},
        slots=[slot],
    )
    assert not archive.slots[0].inherit_advanced
    assert archive.slots[0].defaults.refresh_hour == 8
    assert WeekSlot.model_validate(slot).inherit_timeout
    assert not WeekSlot.model_validate({**slot, "timeout_seconds": 100}).inherit_timeout
