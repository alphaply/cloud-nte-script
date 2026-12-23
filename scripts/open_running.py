"""Reuse an already running local WebUI on a default double-click launch."""

import http.client
import json
import os
import sys
import webbrowser
from contextlib import closing


def desktop_available():
    return sys.platform in {"win32", "darwin"} or bool(
        os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")
    )


def probe(port):
    def get(path):
        # Local loopback only, with no proxy, cookies, redirects or auth headers.
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=1)) as client:
            client.request("GET", "/api/v1/" + path)
            response = client.getresponse()
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError
            data = json.loads(response.read(4096))
            if not isinstance(data, dict):
                raise ValueError
            return data

    health = get("health")
    if (
        health.get("status") != "ok"
        or not isinstance(health.get("version"), str)
        or "build_sha" not in health
    ):
        return False
    auth = get("auth/status")
    return all(isinstance(auth.get(key), bool) for key in ("authenticated", "auth_required"))


def open_running():
    if os.getenv("CLOUD_NTE_HOST", "127.0.0.1") not in {"127.0.0.1", "localhost", "0.0.0.0"}:
        return False
    if os.getenv("CLOUD_NTE_DATA_DIR") or os.getenv("CLOUD_NTE_RELEASE_CHILD"):
        return False
    try:
        port = int(os.getenv("CLOUD_NTE_PORT", "8765"))
        if not 1 <= port <= 65535 or not probe(port):
            return False
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return False
    url = f"http://127.0.0.1:{port}/"
    print(f"Cloud NTE already running: {url}", flush=True)
    if desktop_available():
        webbrowser.open(url)
    return True


if __name__ == "__main__":
    sys.exit(0 if open_running() else 1)
