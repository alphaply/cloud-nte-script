"""Launch the actual native bundle with isolated data, then check its spawned runtime."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    executable = (ROOT / "dist/CloudNTE.app/Contents/MacOS/CloudNTE" if sys.platform == "darwin"
                  else ROOT / "dist/CloudNTE/CloudNTE.exe")
    with tempfile.TemporaryDirectory(prefix="cloud-nte-native-check-") as directory:
        folder = Path(directory)
        env = {key: value for key, value in os.environ.items() if not key.startswith("CLOUD_NTE_")}
        env["CLOUD_NTE_SCHEDULER_ENABLED"] = "false"
        report = folder / "runtime.json"
        subprocess.run([str(executable), "--self-test", str(report)], env=env,
                       check=True, timeout=150)
        result = json.loads(report.read_text(encoding="utf-8"))
        assert result["ok"] and result["spawned_worker"] and result["ocr"], result
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        with (folder / "server.log").open("wb") as log:
            process = subprocess.Popen([str(executable), "--host", "127.0.0.1", "--port", str(port),
                                        "--data-dir", str(folder / "data")], env=env,
                                       stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 60
                origin = f"http://127.0.0.1:{port}"
                while True:
                    if process.poll() is not None:
                        raise RuntimeError((folder / "server.log").read_text(errors="replace"))
                    try:
                        with urllib.request.urlopen(origin + "/api/v1/diagnostics", timeout=2) as response:
                            diagnostics = json.load(response)
                        break
                    except (OSError, urllib.error.URLError):
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.3)
                assert diagnostics["browser_installed"] and diagnostics["ocr_installed"]
                assert diagnostics["auth_required"] is False
                with urllib.request.urlopen(origin, timeout=5) as response:
                    assert b"<html" in response.read()
                result["server"] = result["webui"] = True
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        (ROOT / "build/native-smoke.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    main()
