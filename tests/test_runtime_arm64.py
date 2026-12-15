import importlib.util
import json
from pathlib import Path

import pytest

from cloud_nte.core import config

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "prepare_runtime", ROOT / "scripts/prepare_runtime.py"
)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


@pytest.mark.parametrize("machine", ["arm64", "aarch64"])
def test_linux_arm_browser(monkeypatch, tmp_path, machine):
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.setattr(config.platform, "machine", lambda: machine)
    monkeypatch.delenv("CLOUD_NTE_CHROME_PATH", raising=False)
    settings = config.Settings(runtime_dir=tmp_path)
    target = runtime.platform_target()
    assert target == "linux-arm64"
    assert (
        settings.chrome_path == runtime.chrome_binary(tmp_path, target) == Path("/usr/bin/chromium")
    )
    path = tmp_path / "system-chromium"
    monkeypatch.setenv("CLOUD_NTE_CHROME_PATH", str(path))
    manifest = json.loads((ROOT / "runtime-manifest.json").read_text())
    assert target in manifest["platforms"]
    with pytest.raises(FileNotFoundError):
        runtime.browser(tmp_path, manifest)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    runtime.browser(tmp_path, manifest)
    assert manifest["platform"] == target
    assert settings.chrome_path == Path(manifest["system_chromium"]) == path
    assert manifest["chrome_binary_sha256"] == runtime.file_sha(path)


def test_linux_x64_still_uses_pinned_browser(monkeypatch, tmp_path):
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.setattr(config.platform, "machine", lambda: "x86_64")
    settings = config.Settings(runtime_dir=tmp_path)
    assert runtime.platform_target() == "linux64"
    assert settings.chrome_path == tmp_path / "chrome-linux64" / "chrome"
