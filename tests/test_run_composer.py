from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

from sqlalchemy import select

from cloud_nte.core.models import Run


def test_once_run_uses_snapshot_and_preserves_week(client, app, account):
    url = f"/api/v1/accounts/{account['id']}/week-plan"
    before = client.get(url).json()
    modules = [
        {"id": "short", "kind": "coffee", "params": {"coffee_wait_seconds": 10}},
        {"id": "web", "kind": "cloud_check"},
        {"id": "long", "kind": "coffee", "params": {"coffee_wait_seconds": 90}},
    ]
    body = {
        "account_id": account["id"],
        "task_id": "routine_plan",
        "params": {"modules": modules, "request_id": "same-submit"},
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = list(pool.map(lambda _: client.post("/api/v1/runs", json=body), range(2)))
    assert all(r.status_code == 202 for r in submissions), [r.text for r in submissions]
    run = submissions[0].json()
    assert submissions[1].json()["id"] == run["id"]
    saved = client.get(f"/api/v1/runs/{run['id']}/modules").json()
    assert [m["id"] for m in saved] == ["web", "short", "long"]
    assert [m["params"]["coffee_wait_seconds"] for m in saved[1:]] == [10, 90]
    changed = deepcopy(body)
    changed["params"]["modules"].pop()
    assert client.post("/api/v1/runs", json=changed).status_code == 422
    after = client.get(url).json()
    assert [before[k] for k in ("revision", "slots", "more")] == [
        after[k] for k in ("revision", "slots", "more")
    ]
    with app.state.sessions.begin() as db:
        assert len(list(db.scalars(select(Run)))) == 1
        db.get(Run, run["id"]).status = "cancelled"
    retry = client.post(f"/api/v1/runs/{run['id']}/retry")
    assert retry.status_code == 202 and retry.json()["id"] != run["id"]
    assert client.get(f"/api/v1/runs/{retry.json()['id']}/modules").json() == saved


def test_retired_safe_does_not_block_recomposing_or_retrying_other_modules(client, app, account):
    modules = [{"id": "one", "kind": "mail"}, {"id": "two", "kind": "overworld"}]
    run = client.post("/api/v1/runs", json={
        "account_id": account["id"], "task_id": "routine_plan", "params": {"modules": modules},
    }).json()
    with app.state.sessions.begin() as db:
        row = db.get(Run, run["id"])
        snapshot = deepcopy(row.config_snapshot)
        retired = {"kind": "weekly_safes", "id": "old"}
        snapshot["plan"]["modules"].insert(1, retired)
        snapshot["plan"]["defaults"]["overworld"]["weekly_safes"] = False
        row.config_snapshot = snapshot
        row.params = {**row.params, "modules": [modules[0], retired, modules[1]]}
        row.status = "cancelled"
    restored = client.get(f"/api/v1/runs/{run['id']}/modules").json()
    assert [m["id"] for m in restored] == ["one", "two"]
    assert "weekly_safes" not in restored[1]["params"]["overworld"]
    retry = client.post(f"/api/v1/runs/{run['id']}/retry")
    assert retry.status_code == 202, retry.text
    assert client.get(f"/api/v1/runs/{retry.json()['id']}/modules").json() == restored


def test_retry_scheduled_plan_with_null_modules_uses_saved_plan(client, app, account):
    path = f"/api/v1/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    draft = {key: week[key] for key in ("timezone", "revision", "module_defaults")}
    slot = uuid4().hex
    draft["slots"] = [{"id": slot, "name": "每日日常", "weekday": 5, "time": "06:00", "automatic": True,
                       "defaults": week["base"], "modules": [{"kind": "stamina"}, {"kind": "bagel"}]}]
    saved = client.put(path, json=draft)
    assert saved.is_success, saved.text
    with app.state.sessions.begin() as db:
        previous = app.state.controller.enqueue(db, account["id"], "routine_plan",
            {"plan_id": slot, "timing_id": slot}, source="schedule")
        assert previous.params["modules"] is None
        previous.status = "failed"
        original_id = previous.id
    retry = client.post(f"/api/v1/runs/{original_id}/retry")
    assert retry.status_code == 202, retry.text
    run = retry.json()
    assert run["source"] == "retry" and run["params"]["plan_id"] == slot
    assert run["params"]["timing_id"] == slot and run["params"]["modules"] is None
    assert client.get(f"/api/v1/runs/{run['id']}/modules").json() == client.get(f"/api/v1/runs/{original_id}/modules").json()


def test_once_run_rejects_invalid_sources(client, account):
    base = {"account_id": account["id"], "task_id": "routine_plan"}
    for params in (
        {},
        {"modules": []},
        {"plan_id": "x", "modules": [{"kind": "mail"}]},
        {"modules": [{"kind": "mail", "weekdays": [3]}]},
        {"modules": [{"kind": "mail", "enabled": False}]},
        {"modules": [{"kind": "mail", "id": "a"}, {"kind": "mail", "id": "a"}]},
        {"modules": [{"kind": "mail"}], "timing_id": "scheduled"},
    ):
        assert client.post("/api/v1/runs", json={**base, "params": params}).status_code == 422


def test_history_and_submit_are_account_scoped(client, account):
    from tests.test_sharing import share

    other = client.post("/api/v1/accounts", json={"name": "other"}).json()

    def submit(id):
        return client.post(
            "/api/v1/runs",
            json={
                "account_id": id,
                "task_id": "routine_plan",
                "params": {"modules": [{"kind": "mail"}], "request_id": "same"},
            },
        ).json()["id"]

    mine, theirs = submit(account["id"]), submit(other["id"])
    _, shared = share(client, account["id"])
    assert mine != theirs
    assert client.get(f"{shared}/runs/{mine}/modules").is_success
    assert not client.get(f"{shared}/runs/{theirs}/modules").is_success
