"""Validate production API, a real worker and volume preservation in disposable containers."""

import json
import subprocess
import time

import httpx

NAME = "cloud-nte-acceptance"
VOLUME = "cloud-nte-acceptance-data"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def start():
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
        token = docker("exec", NAME, "cat", "/data/admin-token")
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1", timeout=10) as client:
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
        start()
        assert docker("exec", NAME, "cat", "/data/admin-token") == token
        with httpx.Client(base_url="http://127.0.0.1:18765/api/v1") as client:
            client.post("/auth/login", json={"token": token}).raise_for_status()
            assert client.get("/accounts").json()[0]["id"] == account["id"]
            assert client.get("/runs/" + run["id"]).json()["status"] == "waiting_login"
        print(
            json.dumps(
                {
                    "api": True,
                    "real_worker": True,
                    "logged_out_detection": True,
                    "recreated_container_keeps_data": True,
                    "admin_token_retained": True,
                }
            )
        )
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
        subprocess.run(["docker", "volume", "rm", VOLUME], capture_output=True)


if __name__ == "__main__":
    main()
