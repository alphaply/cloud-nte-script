from queue import Queue

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from cloud_nte.cli import launch_settings
from cloud_nte.core.config import Settings
from cloud_nte.core.models import Run
from cloud_nte.web.api import create_app


def test_passwordless_api_does_not_need_or_create_credentials(settings):
    settings.auth_enabled = False
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/auth/status").json() == {
            "authenticated": True,
            "auth_required": False,
        }
        assert client.get("/api/v1/accounts").status_code == 200
        account = client.post("/api/v1/accounts", json={"name": "local"}).json()
        run = client.post(
            "/api/v1/runs",
            json={
                "account_id": account["id"],
                "task_id": "cloud_time",
            },
        ).json()
        assert client.post(f"/api/v1/runs/{run['id']}/cancel").status_code == 200
        assert client.get(f"/api/v1/runs/{run['id']}/events").status_code == 200
        assert client.post("/api/v1/auth/logout").json()["authenticated"]
        assert not client.cookies
        assert (
            client.post(
                "/api/v1/accounts",
                json={"name": "other"},
                headers={"Origin": "https://elsewhere.invalid"},
            ).status_code
            == 403
        )
    assert not (settings.data_dir / "admin-token").exists()
    assert not (settings.data_dir / ".session-secret").exists()


@pytest.mark.parametrize("task_id", ["login", "daily_routine"])
def test_passwordless_websocket_still_checks_origin_and_input_ownership(settings, task_id):
    settings.auth_enabled = False
    app = create_app(settings)
    with TestClient(app) as client:
        account = client.post("/api/v1/accounts", json={"name": "local"}).json()
        with app.state.sessions.begin() as db:
            run = Run(account_id=account["id"], task_id=task_id, status="running")
            db.add(run)
            db.flush()
            run_id = run.id
        controller = app.state.controller
        commands = Queue()
        controller.active = {"run_id": run_id, "commands": commands}
        controller.latest_frame = {"type": "frame", "data": "fixture"}
        try:
            with pytest.raises(WebSocketDisconnect) as refused:
                with client.websocket_connect(
                    f"/api/v1/runs/{run_id}/control",
                    headers={"Origin": "https://elsewhere.invalid"},
                ):
                    pass
            assert refused.value.code == 1008
            with client.websocket_connect(
                f"/api/v1/runs/{run_id}/control", headers={"Origin": "http://testserver"}
            ) as socket:
                controller.active["frame_sequence"] = 1
                assert socket.receive_json()["type"] == "frame"
                socket.send_json({"type": "key_down", "key": "w"})
                socket.send_json({"type": "release"})
            sent = []
            while not commands.empty():
                sent.append(commands.get_nowait()["type"])
            assert ("key_down" in sent) == (task_id == "login")
            assert ("release" in sent) == (task_id == "login")
        finally:
            controller.active = None


def test_reenabling_auth_keeps_existing_token_and_accounts(settings):
    with TestClient(create_app(settings)) as client:
        token = (settings.data_dir / "admin-token").read_text()
        client.post("/api/v1/auth/login", json={"token": token})
        account = client.post("/api/v1/accounts", json={"name": "retained"}).json()
    settings.auth_enabled = False
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/accounts").json()[0]["id"] == account["id"]
    settings.auth_enabled = True
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/accounts").status_code == 401
        assert (settings.data_dir / "admin-token").read_text() == token
        assert client.post("/api/v1/auth/login", json={"token": token}).status_code == 200
        assert client.get("/api/v1/accounts").json()[0]["id"] == account["id"]


def test_compose_credentials_enable_auth_and_rotate_sessions(tmp_path, monkeypatch):
    options = {"data_dir": tmp_path, "scheduler_enabled": False}
    with TestClient(create_app(Settings(**options))) as client:
        assert client.put("/api/v1/settings/access", json={
            "enabled": True, "password": "saved-password",
        }).status_code == 200
    access_file = tmp_path / ".access.json"
    saved_access = access_file.read_bytes()

    monkeypatch.setenv("CLOUD_NTE_AUTH_PASSWORD", "startup-password")
    monkeypatch.setenv("CLOUD_NTE_AUTH_TOKEN", "startup-access-token")
    with TestClient(create_app(Settings(**options))) as client:
        assert client.get("/api/v1/accounts").status_code == 401
        assert client.get("/api/v1/accounts", headers={"Authorization": "Bearer startup-password"}).status_code == 401
        assert client.get("/api/v1/accounts", headers={"Authorization": "Bearer startup-access-token"}).status_code == 200
        assert client.post("/api/v1/auth/login", json={"token": "saved-password"}).status_code == 401
        assert client.post("/api/v1/auth/login", json={"token": "startup-password"}).status_code == 200
        assert client.get("/api/v1/settings/access").json()["environment_credentials"]
        assert client.put("/api/v1/settings/access", json={"enabled": False}).status_code == 422
        assert client.post("/api/v1/auth/login", json={"token": "startup-access-token"}).status_code == 200
        old_session = dict(client.cookies)

    monkeypatch.setenv("CLOUD_NTE_AUTH_TOKEN", "rotated-access-token")
    with TestClient(create_app(Settings(**options)), cookies=old_session) as client:
        assert client.get("/api/v1/accounts").status_code == 401
        assert client.get("/api/v1/accounts", headers={"Authorization": "Bearer startup-access-token"}).status_code == 401
        assert client.get("/api/v1/accounts", headers={"Authorization": "Bearer rotated-access-token"}).status_code == 200
    assert access_file.read_bytes() == saved_access
    assert not (tmp_path / "admin-token").exists()

    monkeypatch.delenv("CLOUD_NTE_AUTH_PASSWORD")
    monkeypatch.delenv("CLOUD_NTE_AUTH_TOKEN")
    with TestClient(create_app(Settings(**options))) as client:
        assert client.post("/api/v1/auth/login", json={"token": "saved-password"}).status_code == 200


def test_compose_token_alone_does_not_require_a_generated_token(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_AUTH_TOKEN", "startup-access-token")
    with TestClient(create_app(Settings(data_dir=tmp_path, scheduler_enabled=False))) as client:
        assert client.get("/api/v1/accounts").status_code == 401
        assert client.post("/api/v1/auth/login", json={"token": "startup-access-token"}).status_code == 200
    assert not (tmp_path / "admin-token").exists()

def test_native_loopback_defaults_to_no_token(monkeypatch):
    monkeypatch.delenv("CLOUD_NTE_AUTH_ENABLED", raising=False)
    for host in ("127.0.0.1", "localhost", "::1"):
        assert not launch_settings({"host": host}).auth_enabled


def test_explicit_cli_and_environment_override_native_default(monkeypatch):
    monkeypatch.delenv("CLOUD_NTE_AUTH_ENABLED", raising=False)
    assert not launch_settings({"host": "0.0.0.0"}).auth_enabled
    assert launch_settings({"host": "127.0.0.1", "auth_enabled": True}).auth_enabled
    monkeypatch.setenv("CLOUD_NTE_AUTH_ENABLED", "true")
    assert launch_settings({"host": "127.0.0.1"}).auth_enabled
    assert not launch_settings({"auth_enabled": False}).auth_enabled
    monkeypatch.setenv("CLOUD_NTE_AUTH_ENABLED", "false")
    assert not launch_settings({"host": "0.0.0.0"}).auth_enabled
    assert launch_settings({"auth_enabled": True}).auth_enabled
    monkeypatch.delenv("CLOUD_NTE_AUTH_ENABLED")
    monkeypatch.setenv("cloud_nte_auth_enabled", "true")
    assert launch_settings({"host": "127.0.0.1"}).auth_enabled
