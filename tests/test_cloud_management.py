from types import SimpleNamespace

import pytest

from cloud_nte.cloud_management import eligible_gifts, expires_at
from cloud_nte.models import Account, AccountAutomation


def test_expiry_boundaries_and_deduplication():
    now = 1800000000
    def gift(identity, seconds, status=0):
        return {"id": identity, "giveStatus": status, "expireTime": (now + seconds) * 1000}
    rows = [gift("expired", -1), gift("now", 0), gift("soon", 1), gift("edge", 72*3600),
            gift("late", 72*3600+1), gift("taken", 1, 1), gift("invalid", 1, -1),
            gift("soon", 1), {"id": "unknown", "giveStatus": 0, "expireTime": "unknown"}]
    assert [r["id"] for r in eligible_gifts(rows, 3, now)] == ["soon", "edge"]
    assert expires_at("2026-11-20 09:00:00") == expires_at("2026-11-20T01:00:00Z")


def test_binding_and_initial_settings_do_not_create_clock_trigger(client, account, app):
    path = f"/api/v1/accounts/{account['id']}/cloud-management"
    assert client.get(path).json()["waiting_for_binding"]
    with app.state.sessions.begin() as db:
        bound = db.get(Account, account["id"])
        bound.auth_status = "ready"
    config = client.get(path).json()
    assert not config["waiting_for_binding"] and config["expiry_days"] == 3
    assert client.put(path, json={"expiry_days": 8}).status_code == 200
    assert client.get("/api/v1/schedules").json() == []


@pytest.mark.parametrize("kind", ["cloud_time", "cloud_management"])
def test_cloud_checks_are_scheduled_only_as_week_modules(client, account, kind):
    assert client.post("/api/v1/schedules", json={"account_id": account["id"],
        "task_id": kind, "cron": "0 14 * * 6", "enabled": True}).status_code == 422


def test_cloud_configuration_is_snapshotted_and_can_queue_behind_daily(client, account, app):
    client.put(f"/api/v1/accounts/{account['id']}/cloud-management", json={"expiry_days": 7})
    first = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "daily_routine"})
    assert first.status_code == 202
    cloud = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_management"})
    assert cloud.status_code == 202 and cloud.json()["params"]["expiry_days"] == 7
    duplicate = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_management"})
    assert duplicate.json()["id"] == cloud.json()["id"]


@pytest.mark.asyncio
async def test_uncertain_claim_is_reconciled_without_second_click(monkeypatch):
    from unittest.mock import AsyncMock

    from cloud_nte import cloud_management as cloud
    now = 1800000000
    item = {"id": "one", "productName": "临期时长", "giveStatus": 0, "expireTime": (now+1)*1000}
    monkeypatch.setattr(cloud.time, "time", lambda: now)
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(),
        ready_balance=AsyncMock(return_value={"award_notice_observed": False}), page=SimpleNamespace())
    class InterruptedResponse:
        async def __aenter__(self):
            return None
        async def __aexit__(self, *_):
            raise TimeoutError()
    button = SimpleNamespace(click=AsyncMock())
    site.page.locator = lambda *_: button
    site.page.expect_response = lambda *_args, **_kw: InterruptedResponse()
    monkeypatch.setattr(cloud, "CloudSite", lambda _: site)
    monkeypatch.setattr(cloud, "gift_pages", AsyncMock(side_effect=[[item], [{**item, "giveStatus": 1}]]))
    ctx = SimpleNamespace(browser=None, expected_uid="1", account_state={}, persist_state=AsyncMock(), log=lambda _:None)
    result = await cloud.cloud_task(ctx, cloud.CloudParams())
    assert result["status"] == "succeeded" and len(result["cloud_gifts"]) == 1
    assert button.click.await_count == 1
    calls = ctx.persist_state.await_args_list
    assert [call.args[2]["state"] for call in calls] == ["pending", "confirmed", "confirmed"]
    assert calls[-1].args[1].startswith("day:1:")
    assert (await cloud.cloud_task(ctx, cloud.CloudParams()))["message"] == "今日已检查"
    assert button.click.await_count == 1


@pytest.mark.asyncio
async def test_restart_reconciles_pending_gift_before_marking_day_complete(monkeypatch):
    from unittest.mock import AsyncMock

    from cloud_nte import cloud_management as cloud

    now = 1800000000
    monkeypatch.setattr(cloud, "time", SimpleNamespace(time=lambda: now))
    item = {"id": "gift", "giveStatus": 0, "expireTime": (now + 1200) * 1000}
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(), ready_balance=AsyncMock(return_value={}))
    monkeypatch.setattr(cloud, "CloudSite", lambda _: site)
    monkeypatch.setattr(cloud, "gift_pages", AsyncMock(side_effect=[[item], [{**item, "giveStatus": 1}]]))
    ctx = SimpleNamespace(browser=None, expected_uid="1", persist_state=AsyncMock(), log=lambda _:None,
                          account_state={"cloud_receipts":{"gift":{"state":"pending","expires_at":now+1200}}})
    pending = await cloud.cloud_task(ctx, cloud.CloudParams())
    assert pending["status"] == "partial" and pending["cloud_gifts_uncertain"] == ["gift"]
    ctx.persist_state.assert_not_awaited()
    confirmed = await cloud.cloud_task(ctx, cloud.CloudParams())
    assert confirmed["cloud_gifts"] == ["gift"] and confirmed["cloud_gifts_uncertain"] == []
    assert [call.args[1] for call in ctx.persist_state.await_args_list] == [
        "gift", cloud.day_receipt("1", "Asia/Shanghai")]


def test_recovery_ack_is_sent_only_after_commit(client, app, account):
    from queue import Queue

    from cloud_nte.models import Run
    events, commands = Queue(), Queue()
    events.put({"type": "automation_state", "kind": "party_recovery", "id": "ack",
                "identity": "party", "details": {"team_slot": 2}})
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="daily_routine", status="running")
        db.add(run)
        db.flush()
        app.state.controller.drain_events(db, run, {"events": events, "commands": commands})
        assert commands.empty()
    assert commands.get_nowait() == {"type": "state_ack", "id": "ack"}
    with app.state.sessions() as db:
        assert db.get(AccountAutomation, account["id"]).recovery == {"team_slot": 2}


def test_camera_check_is_durable_account_scoped_and_acknowledged_after_commit(client, app, account):
    from queue import Queue

    from cloud_nte.db import make_database
    from cloud_nte.models import Run

    second = client.post("/api/v1/accounts", json={"name": "另一个账号", "expected_uid": "10002"}).json()
    events, commands = Queue(), Queue()
    record = {"version": 1, "uid": "10001", "observed": {"移动镜头修正": "禁用"}}
    events.put({"type": "automation_state", "kind": "heist_camera", "id": "camera_ack",
                "identity": "camera", "details": record})
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="daily_routine", status="running")
        db.add(run)
        db.flush()
        app.state.controller.drain_events(db, run, {"events": events, "commands": commands})
        assert commands.empty()
        database_url = str(db.bind.url)
    assert commands.get_nowait() == {"type": "state_ack", "id": "camera_ack"}
    engine, sessions = make_database(database_url)
    try:
        with sessions() as db:
            assert db.get(AccountAutomation, account["id"]).heist_camera == record
            other = db.get(AccountAutomation, second["id"])
            assert other is None or other.heist_camera == {}
    finally:
        engine.dispose()
