import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.core.models import Account
from cloud_nte.core.schemas import CloudParams
from cloud_nte.web import cloud_management as cloud
from cloud_nte.web.cloud_management import eligible_gifts, expires_at


def test_expiry_boundaries_and_deduplication():
    now = 1800000000
    def gift(identity, seconds, status=0):
        return {"id": identity, "giveStatus": status, "expireTime": (now + seconds) * 1000}
    rows = [gift("expired", -1), gift("now", 0), gift("soon", 1), gift("edge", 72*3600),
            gift("late", 72*3600+1), gift("taken", 1, 1), gift("invalid", 1, -1),
            gift("soon", 1), {"id": "unknown", "giveStatus": 0, "expireTime": "unknown"}]
    assert [r["id"] for r in eligible_gifts(rows, 3, now)] == ["soon", "edge"]
    rows += [gift(None, 10), gift(False, 10), gift("invalid id", 10),
             gift("invalid_status", 10, False), gift("infinite", float("inf"))]
    assert [r["id"] for r in eligible_gifts(rows, None, now)] == ["soon", "edge", "late"]
    assert expires_at("2026-11-20 09:00:00") == expires_at("2026-11-20T01:00:00Z")


@pytest.mark.parametrize("options, enabled", [({}, True), ({"redeem_play_card": False}, False)])
def test_account_form_and_cloud_settings_share_one_default(client, options, enabled):
    accounts = "/api/v1/accounts"
    account = client.post(accounts, json={"name": "示例", **options}).json()
    path = f"{accounts}/{account['id']}"
    assert account["redeem_play_card"] is enabled
    assert client.get(path + "/cloud-management").json()["redeem_play_card"] is enabled
    week = client.get(path + "/week-plan").json()
    assert week["module_defaults"]["cloud_check"]["cloud"]["redeem_play_card"] is enabled
    assert not week["slots"]
    # A legacy client updating other fields must not reset the account preference.
    old = {"claim_daily": False, "redeem_expiring": False, "expiry_days": 8}
    saved = client.put(path + "/cloud-management", json=old).json()
    assert saved["redeem_play_card"] is enabled
    assert client.put(path, json={"name": "改名"}).json()["redeem_play_card"] is enabled
    edited = client.put(path, json={"name": "改名", "redeem_play_card": not enabled}).json()
    assert edited["redeem_play_card"] is not enabled
    current = client.get(path + "/cloud-management").json()
    assert {key: current[key] for key in old} == old
    assert current["redeem_play_card"] is not enabled
    week = client.get(path + "/week-plan").json()
    params = week["module_defaults"]["cloud_check"]
    assert params["cloud"]["redeem_play_card"] is not enabled
    params["cloud"]["redeem_play_card"] = enabled
    changed = client.patch(path + "/week-plan", json={
        "revision": week["revision"], "module": {"kind": "cloud_check", "params": params},
    })
    assert changed.is_success
    assert client.get(accounts).json()[0]["redeem_play_card"] is enabled
    queued = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_management"})
    assert queued.json()["params"]["redeem_play_card"] is enabled


def test_legacy_account_and_saved_slot_keep_their_expiring_rule(client, app):
    from cloud_nte.planning.plans import PlanInput, module_config

    old = {"claim_daily": False, "redeem_expiring": True, "expiry_days": 8}
    with app.state.sessions.begin() as db:
        db.add(Account(name="旧账号", week_settings={"module_defaults": {"cloud_check": {"cloud": old}}}))
    account = client.get("/api/v1/accounts").json()[0]
    assert not account["redeem_play_card"]
    path = f"/api/v1/accounts/{account['id']}/cloud-management"
    assert client.put(path, json={"redeem_play_card": True}).json()["expiry_days"] == 8
    assert client.get("/api/v1/accounts").json()[0]["redeem_play_card"] is True
    plan = PlanInput.from_stored({"name": "旧时段", "modules": [{"kind": "cloud_check", "params": {"cloud": old}}]})
    assert module_config(plan.defaults, plan.modules[0]).cloud == CloudParams(**old, redeem_play_card=False)


@pytest.mark.parametrize("label", ["购买", "立即续费", "付费领取", "兑换 30 元", "已领取", "充值", "领取并支付"])
def test_gift_action_excludes_paid_and_unrecognized_buttons(label):
    assert not cloud.GIFT_ACTION.search(label)
    assert all(cloud.GIFT_ACTION.search(name) for name in ("领取", "免费领取", "立即兑换", " 兑 换 "))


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


@pytest.mark.parametrize("direct", [False, True])
async def test_uncertain_claim_is_reconciled_without_second_click(monkeypatch, direct):
    now = 1800000000
    item = {"id": "one", "productName": "畅玩卡" if direct else "临期时长", "giveStatus": 0,
            "expireTime": (now + (30 * 86400 if direct else 1)) * 1000}
    params = CloudParams(claim_daily=False, redeem_expiring=not direct, redeem_play_card=direct)
    monkeypatch.setattr(cloud, "time", SimpleNamespace(time=lambda: now))
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(),
        ready_balance=AsyncMock(return_value={"award_notice_observed": False}), page=SimpleNamespace())
    class InterruptedResponse:
        async def __aenter__(self):
            return None
        async def __aexit__(self, *_):
            raise TimeoutError()
    button = SimpleNamespace(click=AsyncMock(), wait_for=AsyncMock())
    locator = SimpleNamespace(filter=Mock(return_value=button))
    site.page.locator = Mock(return_value=locator)
    site.page.expect_response = lambda *_args, **_kw: InterruptedResponse()
    monkeypatch.setattr(cloud, "CloudSite", lambda _: site)
    monkeypatch.setattr(cloud, "gift_pages", AsyncMock(side_effect=[[item], [{**item, "giveStatus": 1}]]))
    ctx = SimpleNamespace(browser=None, expected_uid="1", account_state={}, persist_state=AsyncMock(), log=lambda _:None)
    result = await cloud.cloud_task(ctx, params)
    assert result["status"] == "succeeded" and len(result["cloud_gifts"]) == 1
    site.page.locator.assert_called_once_with('.gift-popup:visible .item-panel[data-id="one"] .btn')
    locator.filter.assert_called_once_with(has_text=cloud.GIFT_ACTION)
    assert result["cloud_gifts"][0]["name"] == item["productName"]
    assert button.click.await_count == 1
    calls = ctx.persist_state.await_args_list
    assert [call.args[2]["state"] for call in calls] == ["pending", "confirmed", "confirmed"]
    assert calls[-1].args[1].startswith("day:1:")
    assert (await cloud.cloud_task(ctx, params))["message"] == "今日已检查"
    assert button.click.await_count == 1


async def test_disabled_gifts_never_open_the_gift_list(monkeypatch):
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(), ready_balance=AsyncMock(return_value={}))
    monkeypatch.setattr(cloud, "CloudSite", lambda _: site)
    monkeypatch.setattr(cloud, "gift_pages", AsyncMock())
    ctx = SimpleNamespace(browser=None, expected_uid="1", persist_state=AsyncMock(), account_state={})
    params = CloudParams(claim_daily=False, redeem_expiring=False, redeem_play_card=False)
    assert (await cloud.cloud_task(ctx, params))["status"] == "skipped"
    site.open.assert_not_awaited()
    await cloud.cloud_task(ctx, params.model_copy(update={"claim_daily": True}))
    site.open.assert_awaited_once()
    cloud.gift_pages.assert_not_awaited()


@pytest.mark.browser
async def test_free_claim_buttons_in_offline_gift_popup(monkeypatch, tmp_path):
    """Use the real Playwright selectors against local markup, with no HTTP calls."""
    from cloud_nte.core.config import Settings
    from cloud_nte.runtime.browser import BrowserSession

    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    async with BrowserSession(chrome, tmp_path / "fixture") as browser:
        page = browser.page
        await page.set_content("""
            <script>window.taken = []</script>
            <div class="first-login-panel">
              <button class="tips-panel" onclick="this.parentElement.hidden=true">知道了</button>
            </div>
            <div class="head-board"><button class="gift-btn">礼包</button></div>
            <div class="gift-popup">
              <div class="item-panel" data-id="card">
                <button class="btn" onclick="taken.push('purchase')">立即续费</button>
                <button class="btn" onclick="taken.push('card')">立即兑换</button>
              </div>
              <div class="item-panel" data-id="gift">
                <button class="btn" onclick="taken.push('gift')">领 取</button>
              </div>
            </div>
        """)
        expiry = (cloud.time.time() + 30 * 86400) * 1000

        @asynccontextmanager
        async def response(matches, timeout):
            query = SimpleNamespace(url="https://id.wanmei.com/cloud/game/query/duration/give")
            receive = SimpleNamespace(url="https://id.wanmei.com/cloud/game/receive/duration/give")
            future = asyncio.get_running_loop().create_future()
            yield SimpleNamespace(value=future)
            if matches(query):
                taken = await page.evaluate("taken")
                rows = [{"id": key, "productName": name, "expireTime": expiry,
                         "giveStatus": int(key in taken)}
                        for key, name in (("card", "畅玩卡"), ("gift", "时长礼包"))]
                query.json = AsyncMock(return_value={"code": 0, "result": {"data": rows}})
                future.set_result(query)
            else:
                assert matches(receive)
                receive.finished = AsyncMock()
                future.set_result(receive)

        site = SimpleNamespace(
            page=SimpleNamespace(locator=page.locator, expect_response=response),
            open=AsyncMock(), require_identity=AsyncMock(), ready_balance=AsyncMock(return_value={}),
        )
        monkeypatch.setattr(cloud, "CloudSite", lambda _: site)
        ctx = SimpleNamespace(browser=None, expected_uid="1", persist_state=AsyncMock(),
                              account_state={}, log=Mock())
        result = await cloud.cloud_task(ctx, CloudParams(redeem_play_card=True))
        assert result["status"] == "succeeded"
        assert not await page.locator(".first-login-panel").is_visible()
        assert await page.evaluate("taken") == ["card", "gift"]
        assert [item["name"] for item in result["cloud_gifts"]] == ["畅玩卡", "时长礼包"]
        assert [c.args[2]["state"] for c in ctx.persist_state.await_args_list] == [
            "pending", "confirmed", "pending", "confirmed", "confirmed",
        ]


@pytest.mark.asyncio
async def test_restart_reconciles_pending_gift_before_marking_day_complete(monkeypatch):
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
