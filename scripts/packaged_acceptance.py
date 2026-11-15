"""Validate a frozen Windows server and login-view transport without entering credentials."""

import json
import time
from pathlib import Path

import httpx
from websockets.sync.client import connect


def main():
    base = "http://127.0.0.1:8767"
    for _ in range(60):
        try:
            if httpx.get(base + "/api/v1/health", timeout=2).is_success:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("Frozen service did not become healthy")
    with httpx.Client(base_url=base + "/api/v1") as client:
        auth = client.get("/auth/status").json()
        if auth.get("auth_required", True):
            token = Path("build/packaged-data/admin-token").read_text().strip()
            client.post("/auth/login", json={"token": token}).raise_for_status()
        accounts = client.get("/accounts").json()
        account = (
            accounts[0]
            if accounts
            else client.post("/accounts", json={"name": "packaged acceptance"}).json()
        )
        response = client.post(
            "/runs",
            json={
                "account_id": account["id"],
                "task_id": "login",
                "params": {"timeout_seconds": 120},
            },
        )
        response.raise_for_status()
        run = response.json()
        try:
            deadline = time.monotonic() + 70
            ready = False
            while time.monotonic() < deadline:
                run = client.get("/runs/" + run["id"]).json()
                events = client.get("/runs/" + run["id"] + "/events").json()
                ready = any("输入不会保存" in event["message"] for event in events)
                if ready or run["status"] not in ("queued", "running"):
                    break
                time.sleep(1)
            assert ready, run
            cookie = "; ".join(f"{key}={value}" for key, value in client.cookies.items())
            with connect(
                f"ws://127.0.0.1:8767/api/v1/runs/{run['id']}/control",
                origin=base,
                additional_headers={"Cookie": cookie},
                max_size=8 * 1024 * 1024,
            ) as socket:
                frame = json.loads(socket.recv(timeout=15))
                assert frame["type"] == "frame" and len(frame["data"]) > 1000
            print(
                json.dumps(
                    {
                        "frozen_server": True,
                        "auth_required": auth.get("auth_required", True),
                        "spawn_worker": True,
                        "bundled_chrome": True,
                        "official_login_panel": True,
                        "websocket_frame": True,
                    }
                )
            )
        finally:
            client.post("/runs/" + run["id"] + "/cancel")
            for _ in range(30):
                if not client.get("/diagnostics").json()["active_run_id"]:
                    break
                time.sleep(0.5)
            else:
                raise AssertionError("Worker did not release the execution slot after cancellation")


if __name__ == "__main__":
    main()
