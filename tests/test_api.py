from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.web.api import create_app


def test_authentication_and_cross_origin_rejection(app, settings):
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["build_sha"] == settings.build_sha
        assert client.get("/api/v1/accounts").status_code == 401
        token = (settings.data_dir / "admin-token").read_text()
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"token": token},
                headers={"Origin": "http://evil.invalid"},
            ).status_code
            == 403
        )
        assert client.post("/api/v1/auth/login", json={"token": "wrong"}).status_code == 401
        response = client.post("/api/v1/auth/login", json={"token": token})
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "SameSite=strict" in response.headers["set-cookie"]
        assert client.get("/api/v1/accounts").status_code == 200
        assert client.post("/api/v1/auth/logout").status_code == 200
        assert client.get("/api/v1/accounts").status_code == 401


def test_duplicate_queue_and_cancellation(client, account):
    body = {"account_id": account["id"], "task_id": "cloud_time"}
    first = client.post("/api/v1/runs", json=body)
    assert first.status_code == 202
    assert client.post("/api/v1/runs", json=body).status_code == 409
    run = first.json()
    client.post(f"/api/v1/runs/{run['id']}/cancel")
    assert client.get(f"/api/v1/runs/{run['id']}").json()["status"] == "cancelled"
    assert client.post(f"/api/v1/runs/{run['id']}/retry").status_code == 202


def test_concurrent_enqueues_enforce_account_uniqueness(client, account):
    body = {"account_id": account["id"], "task_id": "cloud_time"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(
            pool.map(lambda _: client.post("/api/v1/runs", json=body).status_code, range(4))
        )
    assert sorted(codes) == [202, 409, 409, 409]


def test_optional_phone_configuration_stays_out_of_events(client, account):
    body = {"name": "autofill", "login_phone": "13800000000"}
    response = client.put("/api/v1/accounts/" + account["id"], json=body)
    assert response.status_code == 200 and response.json()["login_phone"] == body["login_phone"]
    run = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "login"}).json()
    events = client.get("/api/v1/runs/" + run["id"] + "/events").text
    assert body["login_phone"] not in events
    assert (
        client.post("/api/v1/accounts", json={"name": "bad", "login_phone": "123"}).status_code
        == 422
    )


def test_schema_validation_and_paid_time_defaults(client, account):
    catalog = client.get("/api/v1/tasks").json()
    probe = next(task for task in catalog if task["id"] == "browser_probe")
    assert probe["params_schema"]["properties"]["allow_paid_time"]["default"] is False
    for body in (
        {"task_id": "unknown"},
        {"task_id": "cloud_time", "params": {"url": "http://evil.invalid"}},
        {"task_id": "browser_probe", "params": {"observe_seconds": -1}},
    ):
        assert (
            client.post("/api/v1/runs", json={"account_id": account["id"], **body}).status_code
            == 422
        )


def test_schedule_lifecycle_and_validation(client, account):
    body = {"account_id": account["id"], "task_id": "daily_routine", "cron": "0 9 * * *"}
    created = client.post("/api/v1/schedules", json=body).json()
    assert created["enabled"] is False and created["next_run_at"] is None
    enabled = client.put(
        f"/api/v1/schedules/{created['id']}", json={**body, "enabled": True}
    ).json()
    assert enabled["next_run_at"]
    for field in ({"cron": "bad"}, {"timezone": "unknown/timezone"}, {"task_id": "login"}):
        assert client.post("/api/v1/schedules", json={**body, **field}).status_code == 422
    assert client.delete(f"/api/v1/schedules/{created['id']}").status_code == 200


def test_restart_marks_only_running_interrupted(settings):
    app = create_app(settings)
    with TestClient(app):
        with app.state.sessions.begin() as db:
            from cloud_nte.core.models import Account

            first, second = Account(name="a"), Account(name="b")
            db.add_all([first, second])
            db.flush()
            db.add_all(
                [
                    Run(account_id=first.id, task_id="cloud_time", status="running"),
                    Run(account_id=second.id, task_id="cloud_time", status="queued"),
                ]
            )
    restarted = create_app(settings)
    with TestClient(restarted):
        with restarted.state.sessions() as db:
            assert sorted(db.scalars(select(Run.status))) == ["interrupted", "queued"]
            assert "中断" in db.scalar(select(RunEvent.message))


def test_openapi_contains_control_types(client):
    schemas = client.get("/api/v1/openapi.json").json()["components"]["schemas"]
    assert {"AccountView", "RunView", "ScheduleView", "EventView"} <= schemas.keys()


def test_unknown_api_and_static_traversal(client):
    assert client.get("/api/v1/does-not-exist").status_code == 404
    assert client.get("/%2e%2e/pyproject.toml").status_code != 200


def test_game_evidence_is_authenticated_and_scoped(client, account, app, settings):
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="browser_probe", status="succeeded")
        db.add(run)
        db.flush()
        run_id = run.id
        filename = run_id + "_before.png"
        run.result = {"input_evidence": {"before": filename}}
    (settings.data_dir / "artifacts" / filename).write_bytes(b"fixture")
    url = "/api/v1/runs/" + run_id + "/artifact"
    assert client.get(url, params={"name": filename}).content == b"fixture"
    assert client.get(url, params={"name": "../admin-token"}).status_code == 404
    assert client.get(url, params={"name": run_id + "_menu.png"}).status_code == 404
    client.post("/api/v1/auth/logout")
    assert client.get(url, params={"name": filename}).status_code == 401


def test_running_event_failure_screenshots_are_accessible_before_run_finishes(
    client, account, app, settings
):
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="daily_routine", status="running", result=None)
        db.add(run)
        db.flush()
        run_id = run.id
        step_shot = f"{run_id}_courier_failed.png"
        recovery_shot = f"{run_id}_courier_recovery_failed.png"
        unreferenced = f"{run_id}_other.png"
        db.add(
            RunEvent(
                run_id=run_id,
                level="error",
                message="物流派遣：页面异常",
                details={"step": "courier", "details": {"screenshot": step_shot}},
            )
        )
        db.add(
            RunEvent(
                run_id=run_id,
                level="warning",
                message="物流派遣后未能恢复主界面",
                details={
                    "task_phase": {
                        "phase": "recovery_failed",
                        "recovery_screenshot": recovery_shot,
                    }
                },
            )
        )
    (settings.data_dir / "artifacts" / step_shot).write_bytes(b"step-fail-png")
    (settings.data_dir / "artifacts" / recovery_shot).write_bytes(b"recovery-fail-png")
    (settings.data_dir / "artifacts" / unreferenced).write_bytes(b"secret-png")
    url = f"/api/v1/runs/{run_id}/artifact"
    assert client.get(url, params={"name": step_shot}).content == b"step-fail-png"
    assert client.get(url, params={"name": recovery_shot}).content == b"recovery-fail-png"
    assert client.get(url, params={"name": unreferenced}).status_code == 404
    client.post("/api/v1/auth/logout")
    assert client.get(url, params={"name": step_shot}).status_code == 401


@pytest.mark.parametrize("task_id", ["login", "daily_routine"])
def test_live_view_release_is_limited_to_manual_login(client, account, app, task_id):
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id=task_id, status="running")
        db.add(run)
        db.flush()
        run_id = run.id
    controller = app.state.controller
    commands = Queue()
    controller.active = {"run_id": run_id, "commands": commands}
    controller.latest_frame = {"type": "frame", "data": "earlier-room"}
    try:
        with client.websocket_connect(
            f"/api/v1/runs/{run_id}/control", headers={"Origin": "http://testserver"}
        ) as websocket:
            controller.latest_frame = {"type": "frame", "data": "current-room"}
            controller.active["frame_sequence"] = 1
            assert websocket.receive_json()["data"] == "current-room"
            websocket.send_json({"type": "key_down", "key": "w"})
            websocket.send_json({"type": "release"})
        sent = []
        while not commands.empty():
            sent.append(commands.get_nowait()["type"])
        assert "frame" in sent
        assert ("release" in sent) == (task_id == "login")
        assert ("key_down" in sent) == (task_id == "login")
    finally:
        controller.active = None


def test_delete_queued_run_and_reject_non_queued(client, account, app):
    queued = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"})
    assert queued.status_code == 202
    queued_id = queued.json()["id"]
    deleted = client.delete(f"/api/v1/runs/{queued_id}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}
    assert client.get(f"/api/v1/runs/{queued_id}").status_code == 404
    with app.state.sessions() as db:
        assert not list(db.scalars(select(RunEvent).where(RunEvent.run_id == queued_id)))

    cancelled = client.post(
        "/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"}
    ).json()
    assert client.post(f"/api/v1/runs/{cancelled['id']}/cancel").status_code == 200
    assert client.delete(f"/api/v1/runs/{cancelled['id']}").status_code == 409

    with app.state.sessions.begin() as db:
        running = Run(account_id=account["id"], task_id="cloud_time", status="running")
        db.add(running)
        db.flush()
        running_id = running.id
    assert client.delete(f"/api/v1/runs/{running_id}").status_code == 409
    assert client.delete("/api/v1/runs/" + "0" * 32).status_code == 404
