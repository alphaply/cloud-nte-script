import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("platform", [None, "linux/arm64", "linux/amd64"])
def test_standalone_compose_single_file_config(tmp_path, platform):
    docker = shutil.which("docker")
    if not docker or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        pytest.skip("Docker Compose is not installed")
    root = Path(__file__).resolve().parents[1]
    shutil.copyfile(root / "compose.yaml", tmp_path / "compose.yaml")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env.pop("CLOUD_NTE_OCR_PROFILE", None)
    env.pop("CLOUD_NTE_DOCKER_PLATFORM", None)
    if platform:
        env["CLOUD_NTE_DOCKER_PLATFORM"] = platform
    # Historical host settings must not silently replace the values in the deployment file.
    env.update(CLOUD_NTE_PORT="19321", CLOUD_NTE_AUTH_ENABLED="false")
    result = subprocess.run(
        [docker, "compose", "-p", "standalone-test", "config", "--format", "json"],
        cwd=tmp_path, env=env, capture_output=True, check=True, encoding="utf-8",
    )
    services = json.loads(result.stdout)["services"]
    assert set(services) == {"app"}
    app = services["app"]
    assert app.get("platform") == platform
    assert "build" not in app and not app.get("profiles")
    assert "cpus" not in app and "mem_limit" not in app
    assert app["image"] == "ghcr.io/alphaply/cloud-nte-script:latest"
    assert str(app["shm_size"]) == "2147483648"
    assert app["logging"] == {"driver": "json-file", "options": {"max-size": "20m", "max-file": "3"}}
    assert app["environment"]["CLOUD_NTE_AUTH_ENABLED"] == ""
    assert app["environment"]["CLOUD_NTE_AUTH_PASSWORD"] == ""
    assert app["environment"]["CLOUD_NTE_AUTH_TOKEN"] == ""
    assert app["environment"]["CLOUD_NTE_OCR_PROFILE"] == "balanced"
    assert app["environment"]["CLOUD_NTE_TITLE_TIMEOUT_SECONDS"] == "120"
    assert app["environment"]["CLOUD_NTE_WORLD_LOAD_TIMEOUT_SECONDS"] == "180"
    assert app["ports"][0]["host_ip"] == "127.0.0.1" and app["ports"][0]["published"] == "8765"
    assert app["security_opt"] == ["seccomp=unconfined"]
