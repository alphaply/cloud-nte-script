"""Validate production API, a real worker and volume preservation in disposable containers."""

import json
import subprocess
import time

import httpx
from websockets.sync.client import connect

NAME = "cloud-nte-acceptance"
VOLUME = "cloud-nte-acceptance-data"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def start(auth_enabled=None):
    auth_options = (
        []
        if auth_enabled is None
        else ["-e", f"CLOUD_NTE_AUTH_ENABLED={str(auth_enabled).lower()}"]
    )
    docker(
        "run",
        "-d",
        "--name",
        NAME,
        "--label",
        "cloud-nte.acceptance=true",
        "--init",
        "--shm-size=1g",
        "-p",
        "127.0.0.1:18765:8765",
        "-v",
        VOLUME + ":/data",
        *auth_options,
        "cloud-nte:0.1.0-local",
    )
    for _ in range(90):
        try:
            if httpx.get("http://127.0.0.1:18765/api/v1/health", timeout=2).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("Container did not become healthy")


def main():
    # Never replace or remove a pre-existing container or volume.
    for kind, name in (("container", NAME), ("volume", VOLUME)):
        check = subprocess.run(["docker", kind, "inspect", name], capture_output=True)
        if check.returncode == 0:
            raise SystemExit(f"Acceptance resource already exists: {name}")
    docker("volume", "create", "--label", "cloud-nte.acceptance=true", VOLUME)
    try:
        start()
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1", timeout=10) as client:
            status = client.get("/auth/status").json()
            assert status["authenticated"] and not status["auth_required"]
            assert client.get("/accounts").status_code == 200
        docker("stop", "--time", "15", NAME)
        docker("rm", NAME)
        start(auth_enabled=True)
        token = docker("exec", NAME, "cat", "/data/admin-token")
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1", timeout=10) as client:
            assert client.get("/auth/status").json() == {
                "authenticated": False,
                "auth_required": True,
            }
            assert client.get("/accounts").status_code == 401
            client.post("/auth/login", json={"token": token}).raise_for_status()
            account = client.post(
                "/accounts", json={"name": "container acceptance", "expected_uid": "12345"}
            ).json()
            run = client.post(
                "/runs", json={"account_id": account["id"], "task_id": "cloud_time"}
            ).json()
            deadline = time.monotonic() + 150
            while run["status"] in ("queued", "running") and time.monotonic() < deadline:
                time.sleep(1)
                run = client.get("/runs/" + run["id"]).json()
            assert run["status"] == "waiting_login", run
        docker("stop", "--time", "15", NAME)
        docker("rm", NAME)
        start(auth_enabled=False)
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1", timeout=10) as client:
            assert client.get("/auth/status").json() == {
                "authenticated": True,
                "auth_required": False,
            }
            assert client.get("/accounts").json()[0]["id"] == account["id"]
            assert not client.cookies
            login_run = client.post(
                "/runs",
                json={
                    "account_id": account["id"],
                    "task_id": "login",
                    "params": {"timeout_seconds": 120},
                },
            ).json()
            try:
                deadline = time.monotonic() + 70
                while time.monotonic() < deadline:
                    events = client.get(f"/runs/{login_run['id']}/events").json()
                    if any("输入不会保存" in event["message"] for event in events):
                        break
                    time.sleep(1)
                else:
                    raise AssertionError("No official login page available")
                with connect(
                    f"ws://127.0.0.1:18765/api/v1/runs/{login_run['id']}/control",
                    origin="http://127.0.0.1:18765",
                    max_size=8 * 1024 * 1024,
                ) as socket:
                    frame = json.loads(socket.recv(timeout=15))
                    assert frame["type"] == "frame" and len(frame["data"]) > 1000
            finally:
                client.post(f"/runs/{login_run['id']}/cancel").raise_for_status()
                for _ in range(30):
                    if not client.get("/diagnostics").json()["active_run_id"]:
                        break
                    time.sleep(0.5)
                else:
                    raise AssertionError("Login worker did not release the execution slot")
        docker("stop", "--time", "15", NAME)
        docker("rm", NAME)
        start(auth_enabled=True)
        assert docker("exec", NAME, "cat", "/data/admin-token") == token
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1") as client:
            assert client.get("/accounts").status_code == 401
            client.post("/auth/login", json={"token": token}).raise_for_status()
            assert client.get("/accounts").json()[0]["id"] == account["id"]
            assert client.get("/runs/" + run["id"]).json()["status"] == "waiting_login"
        print(
            json.dumps(
                {
                    "api": True,
                    "default_passwordless": True,
                    "real_worker": True,
                    "logged_out_detection": True,
                    "recreated_container_keeps_data": True,
                    "admin_token_retained": True,
                    "passwordless_api": True,
                    "passwordless_login_websocket": True,
                    "reenabled_auth": True,
                }
            )
        )
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
        subprocess.run(["docker", "volume", "rm", VOLUME], capture_output=True)


if __name__ == "__main__":
    main()
