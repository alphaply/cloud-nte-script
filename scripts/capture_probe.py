"""Capture a running game probe for local diagnosis; never capture a login task."""

import argparse
import base64
import subprocess
import time
from pathlib import Path

import httpx
from websockets.sync.client import connect

parser = argparse.ArgumentParser()
parser.add_argument("--wait-video", action="store_true")
parser.add_argument("--delay-seconds", type=float, default=0)
parser.add_argument("--base-url", default="http://127.0.0.1:8765")
parser.add_argument("--data-dir", type=Path, default=Path(".data"))
parser.add_argument("--docker", action="store_true")
args = parser.parse_args()
args.data_dir.mkdir(parents=True, exist_ok=True)
token = (
    subprocess.check_output(
        ["docker", "compose", "exec", "-T", "app", "cat", "/data/admin-token"], text=True
    ).strip()
    if args.docker
    else (args.data_dir / "admin-token").read_text().strip()
)

with httpx.Client(base_url=args.base_url + "/api/v1") as client:
    client.post("/auth/login", json={"token": token}).raise_for_status()
    runs = client.get("/runs").json()
    run = next(
        item for item in runs if item["status"] == "running" and item["task_id"] == "browser_probe"
    )
    if args.wait_video:
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            metric = client.get("/diagnostics").json().get("metrics", {})
            if metric.get("video", {}).get("width", 0) > 0:
                break
            if client.get("/runs/" + run["id"]).json()["status"] != "running":
                raise SystemExit("Probe ended before a video frame could be captured")
            time.sleep(1)
        else:
            raise SystemExit("No video observed during this diagnostic window")
    if args.delay_seconds:
        time.sleep(args.delay_seconds)
    cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    with connect(
        args.base_url.replace("http", "ws", 1) + f"/api/v1/runs/{run['id']}/control",
        origin=args.base_url,
        additional_headers={"Cookie": cookie},
        max_size=8 * 1024 * 1024,
    ) as socket:
        import json

        frame = json.loads(socket.recv(timeout=15))
        (args.data_dir / "probe-diagnostic.jpg").write_bytes(base64.b64decode(frame["data"]))
        print("Saved private probe diagnostic frame")
