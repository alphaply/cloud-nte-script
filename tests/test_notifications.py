import asyncio
import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import SimpleQueue
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, NotificationDelivery, Run, RunEvent, Schedule
from cloud_nte.orchestration import notifications
from cloud_nte.orchestration.run_report import elapsed_label
from cloud_nte.runtime import notifications as transport
from tests.test_sharing import share

GLOBAL = "/api/v1/settings/notifications"
FIELDS = {
    "title": "测试标题",
    "content": '甲说“好”\n"乙"',
    "account": "账号甲",
    "task": "收菜",
    "status": "succeeded",
    "run_id": "sample",
}


@pytest.mark.parametrize("value,label", [
    (0, "0 秒"), (14.9, "15 秒"), (59.5, "1 分"), (621.76, "10 分 22 秒"),
    (3599.9, "1 小时"), (3661, "1 小时 1 分 1 秒"),
])
def test_elapsed_label(value, label):
    assert elapsed_label(value) == label


async def test_scheduled_slot_notifies_once_with_all_modules_at_run_end(client, account, monkeypatch):
    ctrl = client.app.state.controller
    account_path = f"/api/v1/accounts/{account['id']}"
    assert client.put(f"{account_path}/notifications", json={
        "mode": "custom", "channels": ["webhook"], "webhook_url": "https://receiver.test/report",
        "events": ["succeeded", "partial"],
    }).is_success
    plan_path = f"{account_path}/week-plan"
    week = client.get(plan_path).json()
    draft = {key: week[key] for key in ("timezone", "revision", "module_defaults")}
    draft["slots"] = [{
        "id": uuid4().hex, "name": "早间日常", "weekday": 1, "time": "08:00",
        "automatic": True, "defaults": week["base"],
        "modules": [{"kind": "mail"}, {"kind": "coffee"}],
    }]
    response = client.put(plan_path, json=draft)
    assert response.is_success, response.text

    delivered = []

    def deliver(channel, config, fields):
        delivered.append(fields["report"])
        return True, "已受理"

    monkeypatch.setattr(notifications, "deliver", deliver)
    with ctrl.sessions.begin() as db:
        schedule = db.scalars(select(Schedule)).one()
        ctrl.schedules_due(db, schedule.next_run_at)
        run = db.scalars(select(Run)).one()
        assert run.source == "schedule"
        run.status, run.started_at = "running", time.time()
        run_id, modules = run.id, run.config_snapshot["plan"]["modules"]

    events = SimpleQueue()
    expected = []
    for module, status in zip(modules, ("succeeded", "partial"), strict=True):
        expected.append((module["id"], status))
        events.put({
            "type": "step_result", "message": "模块结束", "recorded_at": time.time(),
            "details": {"step": module["kind"], "module_id": module["id"], "status": status},
        })
        with ctrl.sessions.begin() as db:
            ctrl.drain_events(db, db.get(Run, run_id), {"events": events})
            assert db.get(NotificationDelivery, (run_id, "webhook")) is None
        await notifications.dispatch_notifications(ctrl.sessions)
        assert delivered == []

    with ctrl.sessions.begin() as db:
        ctrl.finish(db, db.get(Run, run_id), {"status": "partial", "message": "时段结束"})
    await notifications.dispatch_notifications(ctrl.sessions)
    await notifications.dispatch_notifications(ctrl.sessions)
    report, = delivered
    assert (report["run_id"], report["task"], report["status"]) == (run_id, "早间日常", "partial")
    assert [(step["module_id"], step["status"]) for step in report["steps"]] == expected


async def test_webhook_report_keeps_this_runs_balance_and_individual_receipt_times(client, account, monkeypatch):
    ctrl = client.app.state.controller
    path = f"/api/v1/accounts/{account['id']}/notifications"
    assert client.put(path, json={"mode": "custom", "channels": ["webhook"],
                                  "webhook_url": "https://receiver.test/report"}).is_success
    now = int(time.time())
    steps = [
        {"step": "coffee", "module_id": "first", "name": "收菜", "message": "已领取",
         "status": "succeeded", "elapsed_seconds": 621.76},
        {"step": "coffee", "module_id": "second", "name": "再次收菜", "message": "已跳过",
         "status": "skipped", "elapsed_seconds": 0},
    ]
    with ctrl.sessions.begin() as db:
        run = ctrl.enqueue(db, account["id"], "cloud_time", {})
        run.started_at = now - 3700
        for at, value, uid in [(now - 45, 159, account["expected_uid"]),
                               (now - 20, 321, "other"), (now + 100, 350, account["expected_uid"])]:
            ctrl.event(db, run.id, "体力", details={"account_uid": uid, "account_observation": {
                "resource": "stamina", "observed_at": at, "value": value, "capacity": 360,
                "source": "stamina_screen",
            }})
        for index, step in enumerate(steps):
            ctrl.event(db, run.id, step["message"], details={**step, "recorded_at": now - 40 + index * 8})
        ctrl.finish(db, run, {"status": "partial", "message": "完成两项核对", "steps": steps,
                              "_cloud_balance": {"uid": account["expected_uid"], "checked_at": now,
                              "observed_at": now, "free_minutes": 152, "paid_minutes": 0,
                              "membership_status": "active", "membership_days": 6,
                              "membership_expires_at": "2026-12-08"}})
    with ctrl.sessions.begin() as db:
        db.get(Account, account["id"]).cloud_balance = {"free_minutes": 900, "observed_at": now + 10}
    received = []
    monkeypatch.setattr(notifications, "deliver", lambda channel, config, fields:
                        (received.append(fields) is None, "已受理"))
    await notifications.dispatch_notifications(ctrl.sessions)
    fields, = received
    payload = transport.render(transport.webhook_body(None, "json"), fields)
    report = payload["report"]
    balance = report["balance"]
    assert (balance["freshness"], balance["free_minutes"], balance["paid_minutes"]) == ("current", 152, 0)
    assert (balance["membership_status"], balance["membership_days"], balance["membership_expires_at"]) == (
        "active", 6, "2026-12-08")
    assert [datetime.fromisoformat(s["finished_at"]).timestamp() for s in report["steps"]] == [now - 40, now - 32]
    assert report["started_at"].endswith("+08:00") and report["finished_at"] and report["elapsed_seconds"] >= 60
    assert report["summary"] in fields["content"]
    assert report["stamina"]["value"] == 159
    assert "距离回满：约 20 小时 6 分" in fields["html"]
    assert "耗时：1 小时 1 分" in fields["content"]
    assert "10 分 22 秒" in fields["content"] and report["steps"][0]["elapsed_seconds"] == 621.76
    assert all(t in fields["content"] for t in ("2 小时 32 分钟", "0 小时 0 分钟", "剩余 6 天", "再次收菜"))
    assert transport.render({"steps": "{{steps}}", "paid": "{{paid_minutes}}"}, fields) == {
        "steps": report["steps"], "paid": 0}
    assert transport.render("{{paid_minutes}}", fields, typed=False) == "0"


def test_report_labels_previous_missing_and_future_readings_without_guessing(client, account):
    now = time.time()
    ctrl = client.app.state.controller
    with ctrl.sessions.begin() as db:
        row = db.get(Account, account["id"])
        run = ctrl.enqueue(db, row.id, "cloud_time", {})
        run.started_at, run.finished_at, run.status = now - 30, now, "failed"
        for observed, expected in [(now - 90, "last_known"), (now + 10, "unknown"), (None, "unknown")]:
            row.cloud_balance = {"free_minutes": 0, "membership_status": "expired", "observed_at": observed}
            fields = notifications.message_fields(row, run)
            assert fields["balance"]["freshness"] == expected
            assert fields["free_minutes"] == (0 if expected == "last_known" else None)
            assert ("上次读数" if expected == "last_known" else "尚无读数") in fields["content"]


def test_modes_tokens_and_share_boundaries(client, account):
    path = f"/accounts/{account['id']}/notifications"
    assert client.get(GLOBAL).json()["mode"] == "off"
    assert client.get("/api/v1" + path).json()["mode"] == "inherit"
    other_id = client.post("/api/v1/accounts", json={"name": "账号乙"}).json()["id"]
    _, shared = share(client, account["id"])
    assert client.get(shared + "/settings/notifications").status_code == 403
    assert client.get(shared + f"/accounts/{other_id}/notifications").status_code == 404
    assert client.post(shared + path + "/test").status_code == 403
    config = {
        "mode": "custom",
        "channels": ["serverchan", "pushplus"],
        "events": ["failed"],
        "serverchan_key": "SCTfixture",
        "pushplus_token": "fixture-value",
    }
    response = client.put(shared + path, json=config)
    assert response.is_success, response.text
    assert response.json()["configured"]["serverchan_key"] and "SCTfixture" not in response.text
    assert "fixture-value" not in client.get(shared + path).text
    assert client.get(GLOBAL).json()["channels"] == []
    changed = {
        "mode": "custom",
        "channels": ["pushplus"],
        "events": ["succeeded"],
        "serverchan_key": "",
    }
    assert client.put(shared + path, json=changed).json()["configured"] == {
        "serverchan_key": False,
        "pushplus_token": True,
        "webhook_url": False,
        "webhook_headers": False,
        "webhook_body": False,
    }
    assert client.put(shared + path, json={**changed, "pushplus_token": ""}).status_code == 422
    assert client.put(GLOBAL, json={"mode": "inherit"}).status_code == 422


@pytest.mark.parametrize(
    "channel,key,expected_url,code",
    [
        ("serverchan", "SCTfixture", "https://sctapi.ftqq.com/SCTfixture.send", 0),
        ("serverchan", "sctp123tfixture", "https://123.push.ft07.com/send/sctp123tfixture.send", 0),
        ("pushplus", "fixture", "https://www.pushplus.plus/send", 200),
    ],
)
def test_provider_checks_acknowledgement(monkeypatch, channel, key, expected_url, code):
    replies = iter(({"code": code}, {"code": 400, "msg": "private response"}))

    def receive(url, method, headers, body, **_):
        assert url == expected_url and method == "POST"
        if channel == "pushplus":
            assert json.loads(body) == {
                "token": key,
                "title": FIELDS["title"],
                "content": FIELDS["content"],
                "template": "txt",
            }
        else:
            assert parse_qs(body.decode()) == {
                "title": [FIELDS["title"]],
                "desp": [FIELDS["content"]],
            }
        return True, next(replies)

    monkeypatch.setattr(transport, "request", receive)
    config = {"serverchan_key": key, "pushplus_token": key}
    assert transport.deliver(channel, config, FIELDS)[0]
    ok, message = transport.deliver(channel, config, FIELDS)
    assert not ok and "private response" not in message


def test_custom_webhook_real_local_receiver_and_template_reset(client, account):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_PUT(self):
            received.append(
                (
                    self.path,
                    self.headers.get("X-Fixture"),
                    self.headers["Content-Type"],
                    self.rfile.read(int(self.headers["Content-Length"])).decode(),
                )
            )
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            path = f"/api/v1/accounts/{account['id']}/notifications"
            url = f"http://127.0.0.1:{server.server_port}"
            options = {
                "mode": "custom",
                "channels": ["webhook"],
                "webhook_method": "PUT",
                "webhook_url": url + "/first",
                "webhook_headers": '{"X-Fixture":"offline"}',
                "webhook_body": '{"text":{"account":"{{account}}","message":"{{content}}"}}',
            }
            assert client.put(path, json=options).is_success
            assert client.post(path + "/test").json()[0]["ok"]
            destination, header, mime, body = received[-1]
            assert (destination, header) == ("/first", "offline") and mime.startswith(
                "application/json"
            )
            assert json.loads(body)["text"]["account"] == account["name"] and "测试通知" in body
            change = {
                k: v for k, v in options.items() if k not in {"webhook_body", "webhook_headers"}
            }
            change["webhook_url"] = url + "/second"
            assert not client.put(path, json=change).json()["configured"]["webhook_headers"]
            assert client.post(path + "/test").json()[0]["ok"]
            assert received[-1][1] is None and json.loads(received[-1][3])["status"] == "test"
            assert client.put(
                path,
                json={**change, "webhook_format": "text", "webhook_body": "{{account}} / {{task}}"},
            ).is_success
            assert client.post(path + "/test").json()[0]["ok"]
            assert received[-1][3] == account["name"] + " / 测试通知"
            _, scoped = share(client, account["id"])
            shared_path = scoped + path.removeprefix("/api/v1")
            assert client.put(shared_path, json=change).is_success
            assert not client.post(shared_path + "/test").json()[0]["ok"] and len(received) == 3
        finally:
            server.shutdown()
            thread.join()


async def test_committed_run_uses_its_account_policy_once_and_keeps_task_result(
    client, app, account, monkeypatch
):
    other = client.post("/api/v1/accounts", json={"name": "账号乙"}).json()
    off = client.post("/api/v1/accounts", json={"name": "账号丙"}).json()
    assert client.put(
        GLOBAL,
        json={
            "mode": "custom",
            "channels": ["serverchan"],
            "events": ["succeeded"],
            "serverchan_key": "SCTtest",
        },
    ).is_success
    assert client.put(
        f"/api/v1/accounts/{other['id']}/notifications",
        json={
            "mode": "custom",
            "channels": ["pushplus", "webhook"],
            "events": ["failed"],
            "pushplus_token": "token",
            "webhook_url": "https://example.test/notify",
        },
    ).is_success
    assert client.put(
        f"/api/v1/accounts/{off['id']}/notifications", json={"mode": "off"}
    ).is_success
    received = []

    def send(channel, config, fields):
        received.append((channel, fields["account"], fields["status"]))
        return (False, "网络不可用") if channel == "webhook" else (True, "已受理")

    monkeypatch.setattr(notifications, "deliver", send)
    with app.state.sessions.begin() as db:
        for item, status in (
            (account, "succeeded"),
            (account, "failed"),
            (other, "failed"),
            (off, "succeeded"),
        ):
            run = app.state.controller.enqueue(db, item["id"], "cloud_time", {})
            app.state.controller.finish(db, run, {"status": status, "message": "原任务结果"})
            notifications.enqueue_notifications(db, run)
    await asyncio.gather(
        notifications.dispatch_notifications(app.state.sessions),
        notifications.dispatch_notifications(app.state.sessions),
    )
    await notifications.dispatch_notifications(app.state.sessions)
    assert sorted(received) == sorted(
        [
            ("serverchan", account["name"], "succeeded"),
            ("pushplus", "账号乙", "failed"),
            ("webhook", "账号乙", "failed"),
        ]
    )
    with app.state.sessions() as db:
        assert sorted(db.scalars(select(NotificationDelivery.status))) == ["failed", "sent", "sent"]
        assert all(run.result["message"] == "原任务结果" for run in db.scalars(select(Run)))
        assert any("网络不可用" in e.message for e in db.scalars(select(RunEvent)))


async def test_restart_does_not_repeat_uncertain_or_reroute_stale_notifications(
    client, app, account, monkeypatch
):
    config = {
        "mode": "custom",
        "channels": ["pushplus"],
        "events": ["cancelled", "interrupted"],
        "pushplus_token": "first",
    }
    assert client.put(GLOBAL, json=config).is_success
    with app.state.sessions.begin() as db:
        ctrl = app.state.controller
        a = ctrl.enqueue(db, account["id"], "cloud_time", {})
        ctrl.cancel(db, a)
        b = ctrl.enqueue(db, account["id"], "cloud_time", {})
        b.status = "running"
        db.get(NotificationDelivery, (a.id, "pushplus")).status = "sending"
    ctrl.recover()
    assert client.put(GLOBAL, json={**config, "pushplus_token": "new"}).is_success
    monkeypatch.setattr(notifications, "deliver", lambda *_: pytest.fail("stale delivery"))
    await notifications.dispatch_notifications(app.state.sessions)
    with app.state.sessions() as db:
        assert sorted(db.scalars(select(NotificationDelivery.status))) == ["skipped", "unknown"]


def test_pushplus_html_escapes_dynamic_text_and_prioritizes_failures(monkeypatch):
    from cloud_nte.orchestration.run_report import message_fields, report_snapshot

    report = report_snapshot(None)
    report.update(account="<b>账号</b>", steps=[
        dict(name="已收菜", status="succeeded", message="完成", finished_at=None, elapsed_seconds=60),
        dict(name="排球", status="failed", message="<script>失败</script>", finished_at=None, elapsed_seconds=10),
    ])
    fields = message_fields(snapshot=report)
    assert transport.render({"body": "{{html}}"}, fields) == {"body": fields["html"]}
    assert fields["content"].index("排球") < fields["content"].index("已收菜")
    assert "\n\n" in fields["content"]
    def send(url, method, headers, data, **kwargs):
        payload = json.loads(data)
        assert payload["template"] == "html"
        html = payload["content"]
        assert "<script>" not in html and "&lt;script&gt;" in html
        assert "&lt;b&gt;账号" in html and html.index("排球") < html.index("已收菜")
        return True, {"code": 200}
    monkeypatch.setattr(transport, "request", send)
    assert transport.deliver("pushplus", {"pushplus_token": "local-test"}, fields)[0]


def test_html_report_pairs_text_and_background_even_when_theme_css_is_filtered():
    from cloud_nte.orchestration.run_report import _REPORT_PALETTE, message_fields, report_snapshot

    report = report_snapshot(None)
    report.update(steps=[
        dict(name="排球", status="failed", message="等待\n发球", finished_at=None, elapsed_seconds=1),
        dict(name="家具", status="skipped", message="已领取", finished_at=None, elapsed_seconds=0),
    ])
    fields = message_fields(snapshot=report)
    html = fields["html"]
    before, css_and_body = html.split("<style>")
    css, body = css_and_body.split("</style>")
    assert "color-scheme:light dark" in before
    assert "@media (prefers-color-scheme: dark)" in css
    assert "等待<br>发球" in body
    assert "<style>" not in fields["content"] and "等待\n发球" in fields["content"]
    for role, colors in _REPORT_PALETTE.items():
        selector = ".nte-report" if role == "report" else f".nte-report .nte-{role}"
        rule = css.split(selector + "{", 1)[1].split("}", 1)[0]
        inline = (before + body).split(f'class="nte-{role}" style="', 1)[1].split('"', 1)[0]
        for prop, (light, dark) in colors.items():
            assert f"{prop}:{light};{prop}:light-dark({light},{dark})" in inline
            assert f"{prop}:{dark}!important" in rule

    def luminance(color):
        rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return sum(w * v for w, v in zip((0.2126, 0.7152, 0.0722), linear))

    for theme in (0, 1):
        for role in ("report", "meta", "attention", "done", "balance"):
            background = "balance" if role == "balance" else "report"
            text = "report" if role == "balance" else role
            fg = luminance(_REPORT_PALETTE[text]["color"][theme])
            bg = luminance(_REPORT_PALETTE[background]["background-color"][theme])
            assert (max(fg, bg) + 0.05) / (min(fg, bg) + 0.05) >= 4.5
