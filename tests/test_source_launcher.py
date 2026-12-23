import importlib
import json
import stat
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import pytest


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    script = importlib.import_module("start_source")
    monkeypatch.setattr(script, "WEB", tmp_path / "frontend")
    monkeypatch.setattr(script, "CACHE", tmp_path / ".bootstrap")
    script.WEB.mkdir()
    script.CACHE.mkdir()
    (script.WEB / "src").mkdir()
    (script.WEB / "src" / "App.vue").write_text("one")
    (script.WEB / "package.json").write_text("{}")
    (script.WEB / "package-lock.json").write_text("{}")
    monkeypatch.setattr(script, "node_toolchain", lambda _: ("npm", tmp_path))
    return script


def test_frontend_cache_heals_after_source_or_output_changes(launcher, monkeypatch):
    builds = []
    installs = []

    def npm(command, *, cwd, env):
        if command[1] == "ci":
            entry = cwd / "node_modules/vite/bin/vite.js"
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.touch()
            installs.append(1)
            return
        builds.append(1)
        out = cwd / command[command.index("--outDir") + 1]
        out.mkdir()
        (out / "index.html").write_text("built")
        (out / "asset.js").write_text("asset")

    monkeypatch.setattr(launcher, "checked", npm)
    stamp = launcher.CACHE / "frontend.json"
    stamp.write_text("[]")
    launcher.build_frontend("win64")
    launcher.build_frontend("win64")
    assert (len(installs), len(builds)) == (1, 1)

    (launcher.WEB / "dist/asset.js").unlink()
    launcher.build_frontend("win64")
    assert (len(installs), len(builds)) == (1, 2)

    stamp_before = json.loads(stamp.read_text())
    (launcher.WEB / "src/App.vue").write_text("two")

    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(launcher, "checked", fail)
    with pytest.raises(subprocess.CalledProcessError):
        launcher.build_frontend("win64")
    assert (launcher.WEB / "dist/index.html").read_text() == "built"
    assert json.loads(stamp.read_text()) == stamp_before


def test_full_chrome_matches_the_installed_playwright_driver():
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "runtime-manifest.json").read_text(encoding="utf-8"))
    browsers = files("playwright").joinpath("driver", "package", "browsers.json").read_text(encoding="utf-8")
    chromium = next(item for item in json.loads(browsers)["browsers"] if item["name"] == "chromium")
    assert manifest["chrome_version"] == chromium["browserVersion"]


def test_runtime_manifest_can_be_read_by_the_service_user(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    runtime = importlib.import_module("prepare_runtime")
    output = tmp_path / "runtime"
    monkeypatch.setattr(sys, "argv", ["prepare_runtime.py", "--browser-only", "--output", str(output)])
    monkeypatch.setattr(runtime, "browser", lambda target, manifest: None)
    runtime.main()
    manifest = output / "manifest.json"
    assert json.loads(manifest.read_text())["chrome_version"]
    assert manifest.stat().st_mode & stat.S_IROTH


def test_zip_updates_prepare_before_activation_and_keep_data_path(launcher, tmp_path, monkeypatch):
    from unittest.mock import Mock

    updater = importlib.import_module("source_updates")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="0.1.4.19"')
    tag, sha = "v0.1.4.20", "a" * 40
    tree = tmp_path / ".bootstrap/releases" / f"{tag}-{sha}"
    tree.mkdir(parents=True)
    lookup = Mock(return_value=(tag, sha))
    monkeypatch.setattr(updater, "latest_release", lookup)
    monkeypatch.setattr(updater, "stage_release", lambda *args: tree)
    launch = Mock(side_effect=[1, 0, 0, 0])
    monkeypatch.setattr(updater, "launch", launch)
    paths = ["--data-dir", str(tmp_path / ".data"), "--runtime-dir", str(tmp_path / ".runtime")]
    args = ["--port", "8766"]
    assert updater.run_archive_update(tmp_path, args, paths) is None
    assert not (tree.parent / "active").exists()
    assert updater.run_archive_update(tmp_path, args, paths) == 0
    assert (tree.parent / "active").read_text() == tree.name
    lookup.side_effect = OSError("offline")
    assert updater.run_archive_update(tmp_path, args, paths) == 0
    assert launch.call_args.args == (tree, sha, [*args, *paths], tmp_path)


def test_double_click_reuses_local_cloud_nte_only(launcher, monkeypatch):
    import open_running

    opened = []
    monkeypatch.delenv("CLOUD_NTE_RELEASE_CHILD", raising=False)
    monkeypatch.delenv("CLOUD_NTE_DATA_DIR", raising=False)
    monkeypatch.delenv("CLOUD_NTE_HOST", raising=False)
    monkeypatch.setenv("CLOUD_NTE_PORT", "18766")
    monkeypatch.setattr(open_running, "desktop_available", lambda: True)
    monkeypatch.setattr(open_running.webbrowser, "open", opened.append)
    monkeypatch.setattr(open_running, "probe", lambda port: port == 18766)
    monkeypatch.setattr(sys, "argv", ["start_source.py"])
    monkeypatch.setattr(launcher, "platform_target", lambda: pytest.fail("tried to prepare twice"))
    launcher.main()
    assert opened == ["http://127.0.0.1:18766/"]
    for key, value in [
        ("CLOUD_NTE_PORT", "0"),
        ("CLOUD_NTE_PORT", "not-a-port"),
        ("CLOUD_NTE_DATA_DIR", "/other"),
        ("CLOUD_NTE_HOST", "elsewhere.invalid"),
    ]:
        with monkeypatch.context() as patch:
            patch.setenv(key, value)
            assert not open_running.open_running()
    assert len(opened) == 1


def test_double_click_probe_expects_management_api(launcher, monkeypatch):
    from email.message import Message
    from unittest.mock import Mock

    import open_running

    headers = Message()
    headers["Content-Type"] = "application/json"
    replies = []
    connection = Mock()
    connection.getresponse.side_effect = lambda: replies.pop(0)
    monkeypatch.setattr(open_running.http.client, "HTTPConnection", lambda *a, **k: connection)

    def response(data, status=200):
        return Mock(status=status, headers=headers, read=Mock(return_value=json.dumps(data).encode()))

    health = response(dict(status="ok",version="0.1.5.1",build_sha="test"))
    replies.extend([health, response(dict(auth_required=True,authenticated=False))])
    assert open_running.probe(8765)
    replies.extend([response(dict(status="ok")), health, response({})])
    assert not open_running.probe(8765)
    assert not open_running.probe(8765)
    replies.append(response({}, 302))
    with pytest.raises(ValueError):
        open_running.probe(8765)
