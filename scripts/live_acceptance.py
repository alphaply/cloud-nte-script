"""Explicit local acceptance runner; credentials stay in the local data directory."""

import argparse
import json
import subprocess
import time
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--data-dir", type=Path, default=Path(".data"))
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--queue-seconds", type=int, default=3600)
    parser.add_argument("--observe-seconds", type=int, default=30)
    parser.add_argument("--enter-world", action="store_true")
    parser.add_argument("--exercise-input", action="store_true")
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    token = (
        subprocess.check_output(
            ["docker", "compose", "exec", "-T", "app", "cat", "/data/admin-token"], text=True
        ).strip()
        if args.docker
        else (args.data_dir / "admin-token").read_text().strip()
    )
    with httpx.Client(base_url=args.base_url + "/api/v1", timeout=15) as client:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if client.get('/health',timeout=2).is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.5)
        else:
            raise SystemExit('The control service did not become healthy within 30 seconds')
        client.post("/auth/login", json={"token": token}).raise_for_status()
        accounts = client.get("/accounts").json()
        if len(accounts) != 1:
            raise SystemExit(
                "Use the WebUI to select the account when there is not exactly one account"
            )
        if accounts[0]["auth_status"] != "ready":
            raise SystemExit("Complete manual login first")
        results = []
        for iteration in range(1 if args.probe else 3):
            response = client.post(
                "/runs",
                json={
                    "account_id": accounts[0]["id"],
                    "task_id": "browser_probe" if args.probe else "cloud_time",
                    "params": {
                        "timeout_seconds": args.queue_seconds + args.observe_seconds + 120,
                        "queue_timeout_seconds": args.queue_seconds,
                        "observe_seconds": args.observe_seconds,
                        "enter_world": args.enter_world,
                        "exercise_input": args.exercise_input,
                        "allow_paid_time": False,
                    }
                    if args.probe
                    else {},
                },
            )
            response.raise_for_status()
            run = response.json()
            while run["status"] in ("queued", "running"):
                time.sleep(1)
                run = client.get("/runs/" + run["id"]).json()
            record = {
                "iteration": iteration + 1,
                "run_id": run["id"],
                "status": run["status"],
                "result": run["result"],
            }
            results.append(record)
            print(json.dumps(record, ensure_ascii=True), flush=True)
            if run["status"] != "succeeded":
                break
        name = "probe-acceptance.json" if args.probe else "restart-acceptance.json"
        (args.data_dir / name).write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
