import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_standalone_compose_includes_the_browser_policy(tmp_path):
    docker = shutil.which("docker")
    if not docker or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        pytest.skip("Docker Compose is not installed")
    root = Path(__file__).resolve().parents[1]
    shutil.copyfile(root / "compose.yaml", tmp_path / "compose.yaml")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    # Historical host settings must not silently replace the values in the deployment file.
    env.update(CLOUD_NTE_PORT="19321", CLOUD_NTE_AUTH_ENABLED="false")
    result = subprocess.run(
        [docker, "compose", "-p", "standalone-test", "--profile", "setup", "config", "--format", "json"],
        cwd=tmp_path, env=env, capture_output=True, check=True, encoding="utf-8",
    )
    services = json.loads(result.stdout)["services"]
    app, setup = services["app"], services["prepare-browser"]
    assert "build" not in app and not app.get("profiles")
    assert app["environment"]["CLOUD_NTE_AUTH_ENABLED"] == ""
    assert app["ports"][0]["host_ip"] == "127.0.0.1" and app["ports"][0]["published"] == "8765"
    assert setup["profiles"] == ["setup"] and setup["image"] == app["image"]
    assert not any(m.get("source") == "cloud-nte-data" for m in setup["volumes"])
    [security_option] = app["security_opt"]
    assert security_option.startswith("seccomp=")
    source_policy = root / security_option.removeprefix("seccomp=")
    assert json.loads(setup["command"][1]) == json.loads(source_policy.read_text(encoding="utf-8"))
