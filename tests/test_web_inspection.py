"""Exercise the real manager, process guard and same-origin relay without an account."""

import asyncio
import io
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from filelock import FileLock, Timeout
from PIL import Image

from cloud_nte.core.models import Account, Run
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.inspection import HostedSession
from tests.test_sharing import share


def public_frame():
    output = io.BytesIO()
    Image.new("RGB", (320, 180), "#273841").save(output, format="JPEG")
    return output.getvalue()


def local_console(spec, pipe, stop):
    async def run():
        hosted = HostedSession(spec, pipe)
        folder = Path(spec["data_dir"]) / "game-inspection"
        folder.mkdir(exist_ok=True)
        browser = SimpleNamespace(input=Mock())
        viewer = InspectionViewer(
            browser, folder, control=True, open_window=False, web_origin=hosted.origin
        )
        viewer.start_server()
        viewer.control.ready = True
        data = public_frame()
        viewer.frame = (data, time.monotonic())
        viewer.capture_count = 1
        viewer.task = asyncio.create_task(asyncio.sleep(60))
        try:
            hosted.attached(viewer)
            timer = 312 if spec["seconds"] is not None else None
            viewer.deadline = time.monotonic() + timer if timer is not None else None
            hosted.budget(timer)
            hosted.ready()
            while not stop.is_set() and not viewer.control.quit_requested:
                viewer.last_video_alive = time.monotonic()
                viewer.frame = (data, viewer.last_video_alive)
                await asyncio.sleep(0.04)
        finally:
            await viewer.__aexit__(None, None, None)

    asyncio.run(run())


def login_failure(spec, pipe, stop):
    pipe.send(("error", "login_required", True))


def slow_start(spec, pipe, stop):
    stop.wait(10)


def wait_for(client, phase):
    until = time.monotonic() + 12
    while time.monotonic() < until:
        data = client.get("/api/v1/inspection").json()
        if data["phase"] == phase:
            return data
        time.sleep(0.075)
    pytest.fail(str(data))


def ready(client, account, target=local_console):
    with client.app.state.sessions.begin() as db:
        db.get(Account, account["id"]).auth_status = "ready"
    client.app.state.controller.inspection.target = target
    return dict(account_id=account["id"], minutes=10)


def test_offline_model_switch_before_start_is_owner_only_and_inherited(client, account):
    url = "/api/v1/inspection/profiles"
    key = "not-a-real-model-key"
    first = dict(name="原档案", base_url="https://model.invalid/v1", api_key=key, model="flash")
    action = {"type": "agent_profile_save", "profile": first}
    guest = TestClient(client.app)
    assert guest.post(url, json=action).status_code == 401
    assert client.post(url, json=action, headers={"origin": "https://invalid.test"}).status_code == 403
    _, prefix = share(client, account["id"])
    assert client.post(prefix + "/inspection/profiles", json=action).status_code == 403
    saved = client.post(url, json=action)
    assert saved.status_code == 200 and key not in saved.text and saved.headers["cache-control"] == "no-store"
    original = saved.json()["selected"]
    second = dict(first, id=original, model="group/deepseek", api_key="", effort="medium")
    duplicate = dict(action, profile=second, duplicate=True)
    denied = client.post(url, json=dict(duplicate, profile=dict(second, base_url="https://other.invalid")))
    assert denied.status_code == 400 and key not in denied.text
    saved = client.post(url, json=duplicate)
    assert saved.status_code == 200 and key not in saved.text
    assert [p["model"] for p in saved.json()["profiles"]] == ["flash", "group/deepseek"]
    assert saved.json()["profiles"][1]["has_api_key"]
    current = saved.json()["selected"]
    assert current != original
    for which in (original, current):
        switched = client.post(url, json={"type": "agent_profile_select", "id": which})
        assert switched.json()["selected"] == which
    assert client.post("/api/v1/inspection", json=ready(client, account)).status_code == 202
    assert client.post(url, json=action).status_code == 409
    info = wait_for(client, "ready")
    with client.websocket_connect(info["console_url"] + "ws") as ws:
        active = ws.receive_json()["state"]["agent"]
        assert active["id"] == current and active["effort"] == "medium" and key not in str(active)
    client.delete("/api/v1/inspection/" + info["id"])
    wait_for(client, "idle")


@pytest.mark.parametrize("timer", [{}, {"minutes": None}])
def test_unlimited_console_keeps_its_lease_until_stopped(client, account, timer):
    payload = ready(client, account)
    payload.pop("minutes")
    api = "/api/v1/inspection"
    start = client.post(api, json={**payload, **timer})
    assert start.status_code == 202 and start.json()["expires_at"] is None
    current = wait_for(client, "ready")
    assert current["expires_at"] is None
    with client.websocket_connect(current["console_url"] + "ws") as ws:
        state = ws.receive_json()["state"]
        assert state["ready"] and "remaining_seconds" not in state
    assert client.post(api, json=payload).status_code == 409
    assert client.delete(api + "/" + current["id"]).status_code == 202
    wait_for(client, "idle")


def test_hosted_transport_reuses_owner_login_with_separate_readonly_view(client, account, settings):
    payload = ready(client, account)
    start = client.post("/api/v1/inspection", json=payload)
    assert start.status_code == 202 and start.json()["phase"] == "starting"
    data = wait_for(client, "ready")
    control = data["console_url"]
    assert control.startswith("/c/") and data["expires_at"] - time.time() < 313
    assert client.get(control).status_code == 200
    assert client.get(control + "control.js").status_code == 200
    assert client.post(control + "api", json=dict(type="status")).json()["result"]["ready"]
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/diagnostics").json()["inspection"].get("console_url") is None
    with pytest.raises(Timeout), FileLock(settings.data_dir / ".controller.lock", timeout=0):
        pass
    with client.websocket_connect(control + "ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["hosted"] and not hello["readonly"]
        assert 280 < hello["state"]["remaining_seconds"] <= 312
        ro = urlsplit(hello["readonly_url"])
        assert ro.netloc == "testserver" and ro.path.startswith("/ro/")
        assert control not in ro.path
        ws.send_json({"type": "agent_tools_list", "rid": 10})
        while True:
            event = ws.receive_json()
            if event.get("rid") == 10:
                assert event["ok"] and len(event["result"]) >= 22
                break
    with client.websocket_connect(control + "frames") as ws:
        assert ws.receive_bytes() == public_frame()
    guest = TestClient(client.app)
    assert guest.get(control).status_code == 404
    assert guest.get("/api/v1/inspection").status_code == 401
    assert guest.get(ro.path).status_code == 200
    assert guest.get(ro.path + "frame.jpg").content == public_frame()
    assert guest.get(ro.path + "control.js").status_code == 404
    with guest.websocket_connect(ro.path + "frames?keepalive=1") as ws:
        assert ws.receive_bytes() == public_frame()
        assert ws.receive_json() == {"type": "keepalive", "static": True}
    assert guest.post(ro.path + "api", json={"type": "quit"}).status_code == 404
    with guest.websocket_connect(ro.path + "ws") as ws:
        event = ws.receive_json()
        assert event["readonly"] and "readonly_url" not in event and "agent" not in event["state"]
        assert "remaining_seconds" not in event["state"]
        ws.send_json({"type": "quit", "rid": 8})
        while True:
            event = ws.receive_json()
            if event.get("rid") == 8:
                assert not event["ok"]
                break
    with pytest.raises(WebSocketDisconnect), guest.websocket_connect(control + "ws"):
        pass
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(control + "ws", headers={"origin": "https://invalid.test"}),
    ):
        pass
    assert client.delete("/api/v1/inspection/another").status_code == 409
    assert client.delete("/api/v1/inspection/" + data["id"]).status_code == 202
    wait_for(client, "idle")
    assert client.get(control).status_code == guest.get(ro.path).status_code == 404


def test_inspection_login_share_and_reservations(client, account):
    api = "/api/v1/inspection"
    body = dict(account_id=account["id"])
    assert client.post(api, json=body).status_code == 409
    _, prefix = share(client, account["id"])
    assert client.get(prefix + "/inspection").status_code == 403
    assert client.post(prefix + "/inspection", json=body).status_code == 403
    payload = ready(client, account, slow_start)
    for data in [
        dict(minutes=0),
        dict(minutes=1441),
        dict(allow_paid_time=True),
        dict(command="x"),
    ]:
        assert client.post(api, json={**payload, **data}).status_code == 422
    twin = client.post(
        "/api/v1/accounts", json=dict(name="另一个档案", expected_uid=account["expected_uid"])
    ).json()
    ready(client, twin, slow_start)
    data = client.post(api, json=payload).json()
    assert client.post(api, json=payload).status_code == 409
    for a in (account, twin):
        assert (
            client.post("/api/v1/runs", json=dict(account_id=a["id"], task_id="login")).status_code
            == 409
        )
    ctl = client.app.state.controller
    with client.app.state.sessions.begin() as db:
        queued = ctl.enqueue(db, twin["id"], "cloud_time", {}, source="schedule")
        run_id = queued.id
    client.portal.call(ctl.tick)
    with client.app.state.sessions() as db:
        assert db.get(Run, run_id).status == "queued" and not ctl.workers
    assert client.delete(api + "/" + data["id"]).status_code == 202
    wait_for(client, "idle")
    assert client.post(api, json=payload).status_code == 409


def test_expired_game_login_goes_back_to_account_login(client, account):
    assert (
        client.post("/api/v1/inspection", json=ready(client, account, login_failure)).status_code
        == 202
    )
    assert "重新登录" in wait_for(client, "failed")["message"]
    assert client.get("/api/v1/accounts").json()[0]["auth_status"] == "required"
    assert not client.app.state.controller.inspection.active
