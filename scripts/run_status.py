"""Read local queue diagnostics without printing account IDs or credentials."""

import argparse
import json
from pathlib import Path

import httpx

parser = argparse.ArgumentParser()
parser.add_argument("--base-url", default="http://127.0.0.1:8765")
parser.add_argument("--data-dir", type=Path, default=Path(".data"))
args = parser.parse_args()
with httpx.Client(base_url=args.base_url + "/api/v1", timeout=15) as client:
    client.post(
        "/auth/login", json={"token": (args.data_dir / "admin-token").read_text().strip()}
    ).raise_for_status()
    runs = client.get("/runs").json()
    latest = runs[0] if runs else None
    stats = client.get("/queue/stats").json()
    diagnostics = client.get("/diagnostics").json()
    print(
        json.dumps(
            {
                "run": {k: latest[k] for k in ("status", "task_id", "result")} if latest else None,
                "queue": stats.get("current"),
                "metrics": diagnostics.get("metrics"),
            },
            ensure_ascii=True,
            indent=2,
        )
    )
