from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from cloud_nte.core.models import Run
from cloud_nte.orchestration import tasks, worker
from cloud_nte.runtime.browser import TaskError
from tests.test_sharing import share


def test_refresh_is_scoped_and_retains_last_success_through_failure(client, app, account):
    account_id, uid = account["id"], account["expected_uid"]
    other = client.post("/api/v1/accounts", json={"name": "其他"}).json()
    _, path = share(client, account_id)
    assert client.get(path + "/accounts").json()[0]["cloud_balance"] is None

    def finish(snapshot, status="succeeded"):
        response = client.post(
            path + "/runs", json={"task_id": "cloud_balance", "account_id": account_id}
        )
        assert response.is_success, response.text
        with app.state.sessions.begin() as db:
            run = db.get(Run, response.json()["id"])
            app.state.controller.finish(
                db, run, {"status": status, "message": "测试", "_cloud_balance": snapshot}
            )
            assert run.status == status and "_cloud_balance" not in run.result
        return client.get(path + "/accounts").json()[0]["cloud_balance"]

    success = {
        "uid": uid,
        "observed_at": 10,
        "checked_at": 10,
        "free_minutes": 152,
        "paid_minutes": 0,
        "membership_status": "active",
        "membership_days": 6,
    }
    first = finish(success)
    assert (
        first["free_minutes"] == 152
        and first["paid_minutes"] == 0
        and first["membership_days"] == 6
    )
    last = finish({"uid": uid, "checked_at": 20, "refresh_error": "读取失败"}, "failed")
    assert last == {**first, "checked_at": 20, "refresh_error": "读取失败"}
    assert finish({**success, "uid": "54321", "checked_at": 30}) == last
    assert finish({**success, "checked_at": 12}) == last
    latest = finish(
        {
            **success,
            "free_minutes": 505,
            "membership_status": "inactive",
            "membership_days": None,
            "observed_at": 40,
            "checked_at": 40,
        }
    )
    assert latest["free_minutes"] == 505 and latest["refresh_error"] is None
    assert (
        next(a for a in client.get("/api/v1/accounts").json() if a["id"] == other["id"])[
            "cloud_balance"
        ]
        is None
    )
    rebound = client.put(
        "/api/v1/accounts/" + account_id, json={"name": "新绑定", "expected_uid": "54321"}
    )
    assert rebound.is_success and rebound.json()["cloud_balance"] is None


@pytest.mark.parametrize(
    "outcome,refresh_fails,expected_reads",
    [
        ({"status": "succeeded", "steps": [{"step": "mail"}, {"step": "coffee"}]}, False, 1),
        ({"status": "partial", "steps": [{"step": "mail"}]}, True, 1),
        ({"status": "waiting_login", "code": "account_in_use"}, False, 0),
    ],
)
def test_worker_refreshes_once_after_the_entire_run(
    monkeypatch, tmp_path, outcome, refresh_fails, expected_reads
):
    uid = "10001"
    site = MagicMock()
    site.open = AsyncMock()
    site.account_balance = AsyncMock(
        side_effect=TaskError("balance_unknown", "读取失败") if refresh_fails else None,
        return_value={"uid": uid, "free_minutes": 152},
    )
    session = MagicMock()
    session.__aenter__ = AsyncMock(
        return_value=SimpleNamespace(
            page=SimpleNamespace(url="about:blank"), frames=SimpleNamespace(last_latency_ms=0)
        )
    )
    monkeypatch.setattr(worker, "BrowserSession", lambda *args, **kwargs: session)
    monkeypatch.setattr(worker, "CloudSite", lambda browser: site)
    monkeypatch.setitem(tasks.TASKS["daily_routine"], "run", AsyncMock(return_value=outcome))
    events = Queue()
    worker.worker_main(
        {
            "task_id": "daily_routine",
            "params": {},
            "chrome": "unused",
            "profile": str(tmp_path),
            "headless": True,
            "expected_uid": uid,
            "artifacts": str(tmp_path),
            "run_id": "example",
        },
        events,
        Queue(),
        Event(),
    )
    final = next(event["result"] for event in events.queue if event["type"] == "result")
    balance = final.pop("_cloud_balance")
    assert (
        final == outcome
        and site.open.await_count == site.account_balance.await_count == expected_reads
    )
    if refresh_fails or not expected_reads:
        assert "refresh_error" in balance
    else:
        site.account_balance.assert_awaited_once_with(uid)
        assert balance["free_minutes"] == 152
