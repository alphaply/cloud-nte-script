from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from cloud_nte.core.models import CloudReceipt, Run
from cloud_nte.game.runner import daily_task
from cloud_nte.planning.plans import ModuleInstance, PlanInput


def edit(week):
    return deepcopy(
        {key: week[key] for key in ("timezone", "revision", "slots", "module_defaults")}
    )


def test_police_patrol_can_be_added_to_week_slot_with_own_pickup_retries(client, account):
    path = f"/api/v1/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    catalog = client.get("/api/v1/modules").json()
    assert any(m["kind"] == "overworld_v2" and m["fields"] == ["overworld_v2"] for m in catalog["modules"])
    assert catalog["defaults"]["overworld_v2"]["max_pickup_retries"] == 2
    draft = edit(week)
    draft["slots"] = [dict(id=uuid4().hex, name="警车日常", weekday=1, time=None, automatic=False,
                           defaults=week["base"], modules=[dict(kind="overworld_v2",
                           params={"overworld_v2":{"max_pickup_retries": 1}})])]
    assert client.put(path, json=draft).status_code == 200
    saved = client.get(path).json()
    assert saved["slots"][0]["modules"][0]["params"]["overworld_v2"]["max_pickup_retries"] == 1
    assert saved["module_defaults"]["overworld_v2"]["overworld_v2"]["max_pickup_retries"] == 2


def test_shared_defaults_copy_on_insert_and_confirmation_checks_version(client, account):
    from tests.test_sharing import share

    _, shared = share(client, account["id"])
    path = shared + f"/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    draft = edit(week)
    draft["module_defaults"]["coffee"] = {"coffee_wait_seconds": 60}
    slot_id = uuid4().hex
    draft["slots"] = [
        {
            "id": slot_id,
            "weekday": 1,
            "name": "手动",
            "defaults": week["base"],
            "modules": [{"kind": "coffee"}],
        }
    ]
    creating = client.put(path, json=draft)
    assert creating.is_success, creating.text
    saved = creating.json()
    assert saved["slots"][0]["modules"][0]["params"] == {"coffee_wait_seconds": 60}
    update = edit(saved)
    update["module_defaults"]["coffee"]["coffee_wait_seconds"] = 80
    assert client.put(path, json=update).is_success
    assert client.get(path).json()["slots"][0]["modules"][0]["params"]["coffee_wait_seconds"] == 60
    stale = {
        "account_id": account["id"],
        "task_id": "routine_plan",
        "params": {"plan_id": slot_id, "slot_id": slot_id, "week_revision": saved["revision"]},
    }
    assert client.post(shared + "/runs", json=stale).status_code == 409
    other = client.post("/api/v1/accounts", json={"name": "其他账号"}).json()
    assert client.put(shared + f"/accounts/{other['id']}/week-plan", json=update).status_code == 404


def test_account_card_default_patch_preserves_slots_schedules_and_other_accounts(client, account):
    from tests.test_sharing import share

    _, shared = share(client, account["id"])
    path = shared + f"/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    draft = edit(week)
    draft["slots"] = [dict(id=uuid4().hex, weekday=2, name="收菜", time="09:15", automatic=True,
                           defaults=week["base"], modules=[{"kind": "coffee"}])]
    saved = client.put(path, json=draft).json()
    schedules = client.get(shared + "/schedules").json()
    patch = {"revision": saved["revision"], "module": {"kind": "coffee", "params": {"coffee_wait_seconds": 61}}}
    response = client.patch(path, json=patch)
    assert response.is_success, response.text
    updated = response.json()
    assert updated["module_defaults"] == {**saved["module_defaults"], "coffee": {"coffee_wait_seconds": 61}}
    assert updated["slots"] == saved["slots"] and updated["sources"] == saved["sources"]
    assert updated["revision"] != saved["revision"]
    assert client.get(shared + "/schedules").json() == schedules
    assert client.patch(path, json=patch).status_code == 409
    other = client.post("/api/v1/accounts", json={"name": "乙"}).json()
    assert client.patch(shared + f"/accounts/{other['id']}/week-plan", json=patch).status_code == 404


def test_week_slots_have_own_times_defaults_and_queued_snapshots(client, account, app):
    path = f"/api/v1/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    assert week["slots"] == [] and week["more"][0]["manual"]
    draft = edit(week)
    params = draft["module_defaults"]["stamina"]
    params["combat_team_slot"] = 2
    morning = dict(
        id=uuid4().hex,
        name="早间",
        weekday=1,
        time="02:00",
        automatic=True,
        defaults=week["base"],
        modules=[dict(kind="stamina", params=deepcopy(params))],
    )
    evening = {
        **deepcopy(morning),
        "id": uuid4().hex,
        "name": "晚间",
        "time": None,
        "automatic": False,
    }
    evening["modules"][0]["params"]["combat_team_slot"] = 5
    draft["slots"] = [morning, evening]
    response = client.put(path, json=draft)
    assert response.status_code == 200, response.text
    assert client.put(path, json=draft).status_code == 409
    assert [s["cron"] for s in client.get("/api/v1/schedules").json()] == ["0 2 * * mon"]
    assert client.put(
        "/api/v1/accounts/" + account["id"] + "/cloud-management", json={"expiry_days": 6}
    ).is_success
    current = client.get(path).json()
    draft = edit(current)
    draft["module_defaults"]["stamina"]["combat_team_slot"] = 3
    assert client.put(path, json=draft).is_success
    other = client.post("/api/v1/accounts", json={"name": "乙"}).json()
    foreign = client.get(f"/api/v1/accounts/{other['id']}/week-plan").json()
    assert (
        foreign["slots"] == [] and foreign["module_defaults"]["stamina"]["combat_team_slot"] is None
    )
    with app.state.sessions.begin() as db:
        for slot, team in [(morning, 2), (evening, 5)]:
            r = app.state.controller.enqueue(
                db, account["id"], "routine_plan", {"plan_id": slot["id"]}
            )
            plan = r.config_snapshot["plan"]
            assert plan["weekday"] == 1 and plan["modules"][0]["params"]["combat_team_slot"] == team
    assert (
        client.post(
            "/api/v1/runs",
            json={
                "account_id": other["id"],
                "task_id": "routine_plan",
                "params": {"plan_id": morning["id"]},
            },
        ).status_code
        == 422
    )
    current = client.get(path).json()
    before = edit(current)
    invalid = edit(current)
    invalid["slots"][0]["time"] = None
    assert client.put(path, json=invalid).status_code == 422
    assert edit(client.get(path).json()) == before


def test_existing_account_standalone_game_schedule_appears_in_week_after_upgrade(
    client, account, app
):
    from cloud_nte.planning.plans import migrate_plans

    res = client.post(
        "/api/v1/schedules",
        json={
            "account_id": account["id"],
            "task_id": "daily_routine",
            "cron": "0 8 * * fri",
            "enabled": True,
            "params": {"timeout_seconds": 900},
        },
    )
    assert res.status_code == 201
    with app.state.sessions.begin() as db:
        migrate_plans(db)
        migrate_plans(db)
    view = client.get(f"/api/v1/accounts/{account['id']}/week-plan").json()
    assert [(s["weekday"], s["time"], s["timeout_seconds"]) for s in view["slots"]] == [
        (5, "08:00", 900)
    ]
    saved = client.get("/api/v1/schedules").json()
    assert len(saved) == 1 and saved[0]["next_run_at"] == res.json()["next_run_at"]


def test_legacy_week_is_projected_then_detached_atomically(client, account, app):
    prefix = f"/api/v1/accounts/{account['id']}"
    old = {
        "name": "早间",
        "modules": [{"kind": "mail", "weekdays": [7]}, {"kind": "coffee", "weekdays": [1]}],
        "timings": [
            {"id": "early", "cron": "0 2 * * mon,tue", "enabled": True},
            {"id": "custom", "cron": "15 6 1 * *", "enabled": True},
        ],
    }
    legacy = client.post(prefix + "/plans", json=old).json()
    path = prefix + "/week-plan"
    week = client.get(path).json()
    monday, tuesday = week["slots"]
    assert [m["kind"] for m in monday["modules"]] == ["mail"]
    assert [m["kind"] for m in tuesday["modules"]] == ["coffee"]
    assert any(p["id"] == legacy["id"] and not p["manual"] for p in week["more"])
    r = client.post(
        "/api/v1/runs",
        json={
            "account_id": account["id"],
            "task_id": "routine_plan",
            "params": {"plan_id": legacy["id"], "slot_id": monday["id"]},
        },
    ).json()
    with app.state.sessions.begin() as db:
        assert db.get(Run, r["id"]).config_snapshot["plan"]["modules"][0]["weekdays"] == list(
            range(1, 8)
        )
        due = datetime.fromisoformat("2026-11-17T02:00:00+08:00").timestamp()
        late = app.state.controller.enqueue(
            db,
            account["id"],
            "routine_plan",
            {"plan_id": legacy["id"], "timing_id": "early"},
            source="schedule",
            due=due,
        )
        assert [m["kind"] for m in late.config_snapshot["plan"]["modules"]] == ["coffee"]
    draft = edit(week)
    draft["slots"][0]["time"] = "07:15"
    assert client.put(path, json=draft).is_success
    schedules = client.get("/api/v1/schedules").json()
    assert sorted(s["cron"] for s in schedules) == sorted(
        ["15 7 * * mon", "0 2 * * tue", "15 6 1 * *"]
    )
    assert client.put(path, json=edit(client.get(path).json())).is_success
    assert len(client.get("/api/v1/schedules").json()) == 3
    with app.state.sessions() as db:
        assert db.get(Run, r["id"]).config_snapshot["plan"]["timings"][0]["cron"] == "0 2 * * mon"


@pytest.mark.asyncio
async def test_cloud_only_runs_before_game_and_reuses_durable_natural_day(
    client, account, app, monkeypatch
):
    from cloud_nte.core.db import make_database
    from cloud_nte.game import runner
    from cloud_nte.web import cloud_management as cloud

    at = datetime.fromisoformat("2026-11-16T02:00:00+08:00").timestamp()
    monkeypatch.setattr(cloud, "time", SimpleNamespace(time=lambda: at))
    official = AsyncMock(
        return_value={"status": "skipped", "message": "无可领礼包", "cloud_gifts_uncertain": []}
    )
    game = AsyncMock(return_value={"status": "succeeded", "steps": [], "message": "已完成"})
    monkeypatch.setattr(cloud, "check_official_site", official)
    monkeypatch.setattr(runner, "run_game", game)
    plan = PlanInput(name="早间", weekday=1, modules=[ModuleInstance(kind="cloud_check")])

    async def save(kind, key, details):
        with app.state.sessions.begin() as db:
            db.merge(
                CloudReceipt(
                    account_id=account["id"],
                    receipt_id=key,
                    state=details["state"],
                    details=details,
                )
            )

    ctx = SimpleNamespace(
        plan_config=plan.model_dump(),
        routine_config=plan.defaults.model_dump(),
        expected_uid=account["expected_uid"],
        account_state={},
        persist_state=save,
        emit=Mock(),
    )
    result = await daily_task(ctx, None)
    game.assert_not_awaited()
    assert result["steps"][0]["name"] == "云游戏检查"
    assert client.get(f"/api/v1/accounts/{account['id']}/week-plan").json()["cloud_checked_today"]
    # A new worker starts from the persisted receipt, even across a service restart.
    key = cloud.day_receipt(ctx.expected_uid, "Asia/Shanghai")
    assert key.endswith("2026-11-16")
    with app.state.sessions() as db:
        database_url = str(db.bind.url)
    engine, sessions = make_database(database_url)
    try:
        with sessions() as db:
            ctx.account_state = {
                "cloud_receipts": {key: db.get(CloudReceipt, (account["id"], key)).details}
            }
    finally:
        engine.dispose()
    plan.modules.append(ModuleInstance(kind="mail"))
    ctx.plan_config = plan.model_dump()
    assert (await daily_task(ctx, None))["steps"][0]["message"] == "今日已检查"
    official.assert_awaited_once()
    game.assert_awaited_once()
    at += 86400
    await daily_task(ctx, None)
    assert official.await_count == 2



def test_week_plan_archives_save_apply_and_delete(client, account):
    import uuid

    prefix = f"/api/v1/accounts/{account['id']}/week-plan"
    week = client.get(prefix).json()
    monday = {
        "id": uuid.uuid4().hex,
        "weekday": 1,
        "name": "周一预设",
        "time": None,
        "automatic": False,
        "defaults": week["base"],
        "modules": [],
    }
    saved_res = client.put(
        prefix,
        json={
            "revision": week["revision"],
            "timezone": week["timezone"],
            "module_defaults": week["module_defaults"],
            "slots": [monday],
        },
    )
    assert saved_res.status_code == 200, saved_res.text
    saved_week = saved_res.json()

    archives = client.post(
        prefix + "/archives",
        json={
            "name": "测试周存档",
            "timezone": saved_week["timezone"],
            "module_defaults": saved_week["module_defaults"],
            "slots": saved_week["slots"],
        },
    ).json()
    assert len(archives) == 1
    archive_id = archives[0]["id"]

    # Mutate live slots, verify saving preserves archives, then restore via apply.
    mutated = client.get(prefix).json()
    mutated["slots"][0]["name"] = "临时修改"
    after_edit = client.put(
        prefix,
        json={
            "revision": mutated["revision"],
            "timezone": mutated["timezone"],
            "module_defaults": mutated["module_defaults"],
            "slots": mutated["slots"],
        },
    ).json()
    assert len(after_edit["archives"]) == 1
    assert after_edit["slots"][0]["name"] == "临时修改"

    restored = client.post(f"{prefix}/archives/{archive_id}/apply").json()
    assert restored["slots"][0]["name"] == "周一预设"
    assert restored["slots"][0]["id"] != saved_week["slots"][0]["id"]

    remaining = client.delete(f"{prefix}/archives/{archive_id}").json()
    assert remaining == []
