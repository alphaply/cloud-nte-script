from types import SimpleNamespace

import pytest

from cloud_nte.core.models import Account
from cloud_nte.web.cloud_management import eligible_gifts, expires_at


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

    from cloud_nte.web import cloud_management as cloud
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

    from cloud_nte.web import cloud_management as cloud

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
