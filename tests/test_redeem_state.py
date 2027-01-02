from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, AccountRedeemCodeState, RemoteRedeemCode, Run, RunEvent
from cloud_nte.game import runner
from cloud_nte.orchestration import controller, worker
from cloud_nte.web.redeem import pending_redeem_codes
from tests.test_catalog_schema import CODE
from tests.test_remote_catalog import mock_http, snapshot
from tests.test_sharing import share


def ledger(account):
    return f"/api/v1/accounts/{account['id']}/redeem-codes"


def test_codes_persist_per_account_region_and_case_and_reappear(client, app, account, monkeypatch):
    second = client.post("/api/v1/accounts", json={"name": "另一个账号"}).json()
    path = ledger(account)
    assert client.get(path).json() == {"codes": [], "redeemable_count": 0}
    codes = [
        CODE,
        {**CODE, "region": "国际服"},
        {**CODE, "code": "AA", "status": "expired"},
        {**CODE, "code": "BB", "expires_at": "2022-03-02T12:00:00+08:00"},
    ]
    mock_http(monkeypatch, snapshot(codes=codes))
    assert client.post(path + "/sync").json()["changes"]["added"] == 4
    rows = client.get(path).json()
    assert rows["redeemable_count"] == 2
    assert sum(item["status"] == "expired" for item in rows["codes"]) == 2
    body = {"region": "国服", "code": CODE["code"].upper()}
    for status, count in [("redeemed", 1), ("unredeemed", 2), ("ignored", 1)]:
        changed = client.post(path + "/mark", json={**body, "status": status}).json()
        assert changed["redeemable_count"] == count
        marked = next(row for row in changed["codes"] if row["source"] == "manual_mark")
        assert marked["status"] == status and marked["region"] == "国服"
        assert bool(marked["redeemed_at"]) == (status == "redeemed")
        assert client.get(ledger(second)).json()["redeemable_count"] == 2
    assert [a["redeemable_count"] for a in client.get("/api/v1/accounts").json()] == [1, 2]
    updated = [{**CODE, "code": CODE["code"].lower(), "rewards": "新奖励"}]
    mock_http(monkeypatch, snapshot(codes=updated))
    assert client.post(path + "/sync").json()["changes"] == {"added": 0, "updated": 1, "removed": 3}
    mock_http(monkeypatch, snapshot(codes=[]))
    assert client.post(path + "/sync").json()["ok"]
    assert client.get(path).json()["codes"] == []
    mock_http(monkeypatch, snapshot(codes=updated))
    assert client.post(path + "/sync").json()["ok"]
    (row,) = client.get(path).json()["codes"]
    assert row["status"] == "ignored" and row["rewards"] == "新奖励"
    assert client.get(ledger(second)).json()["redeemable_count"] == 1
    client.post(path + "/mark", json={**body, "status": "redeemed"})
    with app.state.sessions() as db:
        assert len(db.scalars(select(RemoteRedeemCode)).all()) == 1
        (state,) = db.scalars(select(AccountRedeemCodeState)).all()
        assert state.account_id == account["id"] and state.status == "redeemed"


def test_game_feedback_retained_and_invalid_marks_denied(client, app, account, monkeypatch):
    path = ledger(account)
    mock_http(monkeypatch, snapshot())
    assert client.post(path + "/sync").json()["ok"]
    with app.state.sessions.begin() as db:
        db.add(
            AccountRedeemCodeState(
                account_id=account["id"],
                code=CODE["code"].upper(),
                region=CODE["region"],
                status="failed",
                source="auto_game",
                game_feedback="请稍后再试",
                last_attempt_at=12345,
            )
        )
    assert client.get(path).json()["codes"][0]["status"] == "failed"
    body = {"region": "国服", "code": CODE["code"], "status": "redeemed"}
    assert client.post(path + "/mark", json={**body, "status": "already_used"}).status_code == 422
    assert client.post(path + "/mark", json={**body, "code": "not-found"}).status_code == 404
    assert client.post(path + "/mark", json={**body, "account_id": "other"}).status_code == 422
    assert client.get(ledger({"id": "gone"})).status_code == 404
    result = client.post(path + "/mark", json=body).json()["codes"][0]
    assert result["game_feedback"] == "请稍后再试" and result["last_attempt_at"] == 12345
    assert result["source"] == "manual_mark" and result["status"] == "redeemed"
    _, prefix = share(client, account["id"])
    shared = prefix + path.removeprefix("/api/v1")
    assert client.get(shared).status_code == 403
    assert client.post(shared + "/mark", json=body).status_code == 403
    assert client.post(shared + "/run").status_code == 403


def test_run_preflight_busy_and_share_isolation(client, app, account):
    path = ledger(account) + "/run"
    assert client.post(ledger({"id": "gone"}) + "/run").status_code == 404
    assert client.post(path).status_code == 409
    with app.state.sessions.begin() as db:
        for fields in [dict(region="国际服"), dict(code="Past", expires_at="2021-01-01T00:00:00Z"),
                       dict(code="Old", status="expired"), dict(code="Retry")]:
            db.add(RemoteRedeemCode(**{**CODE, **fields}))
        db.add(AccountRedeemCodeState(account_id=account["id"], region="国服", code="RETRY", status="failed"))
    denied = client.post(path)
    assert denied.status_code == 409 and denied.json()["detail"] == "没有可领取的国服兑换码"
    with app.state.sessions.begin() as db:
        assert [r["code"] for r in pending_redeem_codes(db, account["id"], retry_failed=True)] == ["Retry"]
        db.add(RemoteRedeemCode(**CODE))
    modules = client.get("/api/v1/modules").json()
    definition = next(m for m in modules["modules"] if m["kind"] == "redeem")
    assert definition["available"] and definition["name"] == "自动领兑换码" and definition["requirement"]
    assert "redeem" not in modules["defaults"]["steps"]
    _, prefix = share(client, account["id"])
    assert client.post(prefix + path.removeprefix("/api/v1")).status_code == 403
    assert client.post(prefix + "/runs", json={"account_id": account["id"], "task_id": "redeem_codes"}).status_code == 403
    draft = {"modules": [{"kind": "redeem"}]}
    assert client.post(prefix + "/runs", json={
        "account_id": account["id"], "task_id": "routine_plan", "params": draft,
    }).status_code == 403
    assert client.post(prefix + f"/accounts/{account['id']}/plans", json={**draft, "name": "代领"}).status_code == 403
    created = client.post(path)
    assert created.status_code == 202
    run = created.json()
    assert run["account_id"] == account["id"] and run["task_id"] == "redeem_codes" and run["status"] == "queued"
    assert not run["params"]["retry_failed"] and "pending_redeem_codes" not in run["params"]
    busy = client.post(path)
    assert busy.status_code == 409 and busy.json()["run_id"] == run["id"]


def dispatch_receipt(app, account, run_id, details, *, pending=False, uid=None):
    active = {"events": Queue(), "commands": Queue(), "expected_uid": account["expected_uid"]}
    event = {"type": "automation_state" if pending else "redeem_outcome", "id": "receipt",
             "kind": "redeem_pending" if pending else "redeem_outcome", "details": details,
             "account_uid": uid or account["expected_uid"]}
    active["events"].put(event)
    with app.state.sessions.begin() as db:
        app.state.controller.drain_events(db, db.get(Run, run_id), active)
        assert active["commands"].empty()  # Never allow submission before SQLite COMMIT.
    ack = active["commands"].get_nowait()
    assert ack["type"] == "state_ack" and ack["id"] == "receipt"
    return ack.get("accepted", True)


@pytest.mark.parametrize(("feedback", "statuses", "retained"), [
    (["兑换成功，请稍后前往邮箱领取。", "兑换成功"], ["redeemed", "redeemed"], False),
    (["兑换码已经被使用", "兑换码未在有效期内"], ["already_used", "expired"], True),
])
async def test_phone_batch_commits_each_receipt_before_reopening_from_menu(
    client, account, app, monkeypatch, feedback, statuses, retained,
):
    from cloud_nte.game.modules.daily import redeem
    from tests.test_redeem_module import (
        EXPANDED,
        GRID,
        MORE,
        hit,
        mock_game,
        phone_form,
        phone_screen,
    )

    path = ledger(account)
    first, second = "MIRTH", "YHDOUYIN1105"
    with app.state.sessions.begin() as db:
        for code, region in [(first, "国服"), (second, "国服"), ("COMEBACK", "国际服")]:
            db.add(RemoteRedeemCode(**{**CODE, "code": code, "region": region}))
        rows = pending_redeem_codes(db, account["id"])
    run_id = client.post(path + "/run").json()["id"]
    screens = [GRID, MORE, phone_form(), phone_form(first), phone_form(first)]
    if retained:
        # A used code leaves its banner over the original form, unlike a successful claim.
        screens.append([*phone_form(first), hit(feedback[0])])
    screens.extend([EXPANDED, phone_form(), phone_form(second), phone_form(second)])
    game = mock_game(monkeypatch, screens, feedback)
    game.current = phone_screen()
    recorded = []

    async def persist(kind, code, details):
        assert dispatch_receipt(app, account, run_id, details, pending=kind == "redeem_pending")
        if kind == "redeem_outcome":
            recorded.append(code)
            assert game.browser.page.keyboard.type.await_count == len(recorded)
            assert game.tap.await_args.args == (.635, .703)
            game.ensure_map.assert_not_awaited()
            ledger_now = client.get(path).json()
            assert ledger_now["redeemable_count"] == client.get("/api/v1/accounts").json()[0]["redeemable_count"]
            assert ledger_now["redeemable_count"] == 3 - len(recorded)
            assert {r["code"] for r in ledger_now["codes"] if r["redeemable"]} == (
                {first, second, "COMEBACK"} - set(recorded)
            )
            row = next(r for r in ledger_now["codes"] if r["code"] == code)
            expected = statuses[len(recorded) - 1]
            assert row["status"] == expected and row["source"] == "auto_game"
            assert bool(row["redeemed_at"]) == (expected == "redeemed")
            assert row["game_feedback"] == details["game_feedback"] == feedback[len(recorded) - 1]

    game.ctx.persist_state = persist
    result = await redeem.redeem_codes(game, pending_codes=rows)
    assert result.verified and recorded == [first, second]
    assert [row["status"] for row in result.details["outcomes"]] == statuses
    assert [a.args[0] for a in game.press.await_args_list].count("Escape") == int(retained)
    assert [a.args[0] for a in game.browser.page.keyboard.type.await_args_list] == recorded
    assert [a.args for a in game.tap.await_args_list] == [
        redeem.PHONE_MORE, (.837, .256), (.31, .518), (.635, .703),
        (.83672, .25556), (.31, .518), (.635, .703),
    ]
    game.ensure_map.assert_awaited_once()
    game.capture_evidence.assert_not_awaited()
    with app.state.sessions() as db:
        assert pending_redeem_codes(db, account["id"]) == []


@pytest.mark.browser
async def test_open_redeem_center_follows_account_receipts(client, account, app, settings):
    from playwright.async_api import async_playwright, expect

    from cloud_nte.core.config import Settings

    desktop = Settings()
    if not desktop.chrome_path.exists() or not (desktop.frontend_dir / "index.html").is_file():
        pytest.skip("Prepare pinned Chrome and build the WebUI")
    settings.frontend_dir = desktop.frontend_dir
    with app.state.sessions.begin() as db:
        db.add(RemoteRedeemCode(**{**CODE, "code": "MIRTH"}))
        db.add(RemoteRedeemCode(**{**CODE, "code": "YHDOUYIN1105"}))
    run_id = client.post(ledger(account) + "/run").json()["id"]
    receipt = dict(region="国服", code="MIRTH", status="redeemed", game_feedback="兑换成功")
    assert dispatch_receipt(app, account, run_id, receipt, pending=True)

    # Route the built UI and its normal polling to this test's isolated database.
    async def serve(route):
        if route.request.method != "GET" or not route.request.url.startswith("http://testserver/"):
            return await route.abort()
        response = client.get(route.request.url)
        await route.fulfill(status=response.status_code, body=response.content,
                            content_type=response.headers["content-type"])

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=str(desktop.chrome_path))
        page = await browser.new_page()
        await page.route("**/*", serve)
        await page.goto("http://testserver/#/workspace")
        link = page.get_by_role("button", name="兑换码中心")
        await expect(link).to_contain_text("可兑换 2")
        await link.click()
        row = page.locator("article").filter(has_text="MIRTH")
        await expect(row).to_contain_text("待核对")
        assert dispatch_receipt(app, account, run_id, receipt)
        await expect(row).to_contain_text("已兑换", timeout=8000)
        await expect(row).to_contain_text("兑换成功")
        await expect(link).to_contain_text("可兑换 1")
        await expect(page.get_by_text("可兑换 1 条", exact=True)).to_be_visible()

        other = page.locator("article").filter(has_text="YHDOUYIN1105")
        await expect(other).to_contain_text("未兑换")
        unknown = dict(region="国服", code="YHDOUYIN1105", status="failed", game_feedback="请稍后再试")
        assert dispatch_receipt(app, account, run_id, unknown, pending=True)
        assert dispatch_receipt(app, account, run_id, unknown)
        with app.state.sessions.begin() as db:
            db.get(Run, run_id).status = "partial"
        await expect(other).to_contain_text("待核对", timeout=8000)
        await expect(other).to_contain_text("请稍后再试")
        await expect(link).to_contain_text("可兑换 1")
        await browser.close()


@pytest.mark.parametrize("status", ["redeemed", "already_used", "expired", "failed"])
def test_durable_per_code_receipts_and_no_replay_after_interruption(client, account, app, status):
    path = ledger(account)
    with app.state.sessions.begin() as db:
        db.add(RemoteRedeemCode(**CODE))
        db.add(AccountRedeemCodeState(account_id=account["id"], region="国服", code=CODE["code"].lower()))
    other = client.post("/api/v1/accounts", json={"name": "另一个账号"}).json()
    run_id = client.post(path + "/run").json()["id"]
    receipt = {"region": "国服", "code": CODE["code"], "status": status, "game_feedback": "本次游戏反馈"}
    assert not dispatch_receipt(app, account, run_id, receipt, uid="other")
    assert not dispatch_receipt(app, account, run_id, {**receipt, "region": "国际服"})
    assert dispatch_receipt(app, account, run_id, receipt, pending=True)
    assert not dispatch_receipt(app, account, run_id, receipt, pending=True)
    with app.state.sessions() as db:
        assert not pending_redeem_codes(db, account["id"])
        assert db.scalar(select(AccountRedeemCodeState)).status == "failed"
    assert dispatch_receipt(app, account, run_id, receipt)
    with app.state.sessions() as db:
        (state,) = db.scalars(select(AccountRedeemCodeState)).all()
        assert state.status == status and state.source == "auto_game"
        assert state.game_feedback == "本次游戏反馈" and state.last_attempt_at
        assert bool(state.redeemed_at) == (status == "redeemed")
        assert db.get(Run, run_id).result is None  # No terminal worker result required.
        assert not pending_redeem_codes(db, account["id"])
        assert len(pending_redeem_codes(db, other["id"])) == 1
    assert client.get(path).json()["codes"][0]["status"] == status


def test_ignore_after_dispatch_blocks_submit_and_wins_over_late_receipt(client, account, app, monkeypatch):
    path = ledger(account)
    with app.state.sessions.begin() as db:
        db.add(RemoteRedeemCode(**CODE))
    run_id = client.post(path + "/run").json()["id"]
    body = {"region": "国服", "code": CODE["code"], "status": "ignored"}
    assert client.post(path + "/mark", json=body).status_code == 200
    receipt = {**body, "status": "redeemed", "game_feedback": "兑换成功"}
    assert not dispatch_receipt(app, account, run_id, receipt, pending=True)
    dispatch_receipt(app, account, run_id, receipt)
    marked = client.get(path).json()["codes"][0]
    assert marked["status"] == "ignored" and marked["source"] == "manual_mark"
    assert marked["last_attempt_at"] is None and not marked["game_feedback"]
    monkeypatch.setattr(controller, "mp", Mock(get_context=Mock(side_effect=AssertionError("worker started"))))
    with app.state.sessions.begin() as db:
        run = db.get(Run, run_id)
        app.state.controller._start_worker(db, run, db.get(Account, account["id"]), 0)
        assert run.status == "skipped" and run.result["verified"]


def test_single_code_selection_never_falls_back_to_a_batch(client, account, app, monkeypatch):
    with app.state.sessions.begin() as db:
        db.add(RemoteRedeemCode(**CODE))
        db.add(RemoteRedeemCode(**{**CODE, "code": "Other", "region": "国际服"}))
    run = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "redeem_codes",
        "params": {"only_code": "Other"}}).json()
    assert not dispatch_receipt(app, account, run["id"], CODE, pending=True)
    monkeypatch.setattr(controller, "mp", Mock(get_context=Mock(side_effect=AssertionError("worker started"))))
    with app.state.sessions.begin() as db:
        stored = db.get(Run, run["id"])
        app.state.controller._start_worker(db, stored, db.get(Account, account["id"]), 0)
        assert stored.status == "skipped" and stored.result["verified"]
        assert not db.scalar(select(AccountRedeemCodeState))


@pytest.mark.parametrize("mode", ["batch", "checklist", "single"])
def test_offline_run_from_web_to_worker_and_committed_ledger(client, account, app, monkeypatch, mode):
    from tests.test_redeem_module import ENTRY, mock_game, pending, typed

    path = ledger(account)
    with app.state.sessions.begin() as db:
        db.add_all([RemoteRedeemCode(**CODE), RemoteRedeemCode(**{**CODE, "region": "国际服"})])
    if mode == "checklist":
        run_id = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "routine_plan",
            "params": {"modules": [{"kind": "redeem"}]}}).json()["id"]
    elif mode == "single":
        run_id = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "redeem_codes",
            "params": {"only_code": CODE["code"]}}).json()["id"]
        # A sync may add more eligible national codes while the task is queued.
        with app.state.sessions.begin() as db:
            db.add(RemoteRedeemCode(**{**CODE, "code": "NewAfterQueueing"}))
    else:
        run_id = client.post(path + "/run").json()["id"]

    # Build the real dispatch spec, but use in-memory channels and no child process.
    ctrl = app.state.controller
    context = Mock(Queue=Queue, Event=Event)
    monkeypatch.setattr(controller, "mp", Mock(get_context=Mock(return_value=context)))
    monkeypatch.setattr(controller, "ProcessGuard", Mock())
    with app.state.sessions.begin() as db:
        ctrl._start_worker(db, db.get(Run, run_id), db.get(Account, account["id"]), 0)
    active = ctrl.workers.pop(run_id)
    active.update(active.pop("launch").result(timeout=5))
    spec = active["commands"].get_nowait()
    assert spec["pending_redeem_codes"] == [pending()]
    game = mock_game(monkeypatch, [*ENTRY, typed(CODE["code"]), typed(CODE["code"]), []], ["兑换成功，请前往邮件"])

    async def offline_game(ctx, params, operation, **kwargs):
        if mode == "single":
            assert kwargs["read_only_entry"] is True
        game.ctx = ctx
        return await operation(game, None)

    monkeypatch.setattr(runner, "run_game", offline_game)
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=SimpleNamespace(
        page=SimpleNamespace(url="about:blank"), frames=SimpleNamespace(last_latency_ms=0),
    ))
    monkeypatch.setattr(worker, "BrowserSession", lambda *a, **kw: session)
    monkeypatch.setattr(worker, "CloudSite", Mock(return_value=SimpleNamespace(
        open=AsyncMock(), account_balance=AsyncMock(return_value={"uid": account["expected_uid"]}),
    )))

    def deliver(event, timeout):
        active["events"].put(event)
        with app.state.sessions.begin() as db:
            ctrl.drain_events(db, db.get(Run, run_id), active)

    worker.worker_main(spec, SimpleNamespace(put=deliver), active["commands"], active["cancel"])
    assert active["result"]["status"] == "succeeded", active["result"]
    with app.state.sessions() as db:
        receipts = [e.details["redeem_outcome"] for e in db.scalars(select(RunEvent)) if "redeem_outcome" in e.details]
        assert len(receipts) == 1 and receipts[0]["code"] == CODE["code"]
    rows = client.get(path).json()["codes"]
    assert {r["region"]: r["status"] for r in rows if r["code"] == CODE["code"]} == {
        "国服": "redeemed", "国际服": "unredeemed",
    }
    if mode == "single":
        assert next(r for r in rows if r["code"] == "NewAfterQueueing")["status"] == "unredeemed"
