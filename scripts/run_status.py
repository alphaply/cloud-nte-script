"""Read local queue diagnostics without printing account IDs or credentials."""

import argparse
import json
import subprocess
from pathlib import Path

import httpx

parser = argparse.ArgumentParser()
parser.add_argument("--base-url", default="http://127.0.0.1:8765")
parser.add_argument("--data-dir", type=Path, default=Path(".data"))
parser.add_argument("--docker", action="store_true")
args = parser.parse_args()
token = (
    subprocess.check_output(
        ["docker", "compose", "exec", "-T", "app", "cat", "/data/admin-token"], text=True
    ).strip()
    if args.docker
    else (args.data_dir / "admin-token").read_text().strip()
)
with httpx.Client(base_url=args.base_url + "/api/v1", timeout=15) as client:
    client.post("/auth/login", json={"token": token}).raise_for_status()
    runs = client.get("/runs").json()
    latest = runs[0] if runs else None
    stats = client.get("/queue/stats").json()
    diagnostics = client.get("/diagnostics").json()
    print(
        json.dumps(
            {
                "run": {k: latest[k] for k in ("status", "task_id")} if latest else None,
                "queue": stats.get("current"),
                "metrics": diagnostics.get("metrics"),
            },
            ensure_ascii=True,
            indent=2,
        )
    )
