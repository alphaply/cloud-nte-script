"""Offline desktop lifecycle tests. These tests never start a game or fetch a runtime."""

import asyncio
import hashlib
import importlib
import json
import os
import queue
import socket
import stat
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from cloud_nte import __version__
from cloud_nte.core.config import Settings
from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, AppPreference, Run
from desktop import prepare, release_assets, windows_smoke

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "desktop" / "resources"


@pytest.mark.parametrize("legacy", [True, False])
def test_update_reports_window_rate_throttling_and_mirror_retries(engine, monkeypatch, legacy):
    from cloud_nte.updater.models import DownloadSource

    shown = []
    now = 0.
    monkeypatch.setattr(engine.launcher, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(engine.launcher, "emit", lambda event, **row: shown.append(row))
    report = engine.updates.download_progress(31, 55)
    first = 1 if legacy else DownloadSource("加速源", 1, 5, "current.zip")
    second = 2 if legacy else DownloadSource("直连源", 2, 5, "current.zip", "速度过低")
    report(first, 0, 10_000_000)
    now = .15
    report(first, 1000, 10_000_000)
    assert len(shown) == 1
    now = .5
    report(first, 2_000_000, 10_000_000)
    assert shown[-1]["transfer"]["bytes_per_second"] == 4_000_000
    for now in (1., 1.5, 2., 2.5):
        report(first, int(2_000_000 + (now - .5) * 80_000), 10_000_000)
    assert shown[-1]["transfer"]["bytes_per_second"] == 80_000
    report(second, 0, 10_000_000)
    change = shown[-1]["transfer"]
    assert change["index"] == 2 and change["retry"] and change["received"] == 0
    assert change["bytes_per_second"] == 0
    if not legacy:
        assert change["source"] == "直连源" and change["count"] == 5
        assert change["file"] == "current.zip" and change["reason"] == "速度过低"
    now += .1
    report(second, 10_000_000, 10_000_000)
    percents = [row["percent"] for row in shown]
    assert percents == sorted(percents) and percents[0] == 31 and percents[-1] == 55
    assert shown[-1]["transfer"]["received"] == 10_000_000


def test_sync_uses_elapsed_heartbeats_and_preserves_update_progress(engine, runtime, monkeypatch):
    shown = []
    heartbeat = threading.Event()
    attempts = []

    def emit(event, **row):
        shown.append(row)
        if row.get("transfer", {}).get("elapsed", 0) >= 1:
            heartbeat.set()

    def run(self, args, **kwargs):
        if args[1] == "export":
            return SimpleNamespace(stdout=b"requirements")
        if args[1] != "pip":
            return
        assert args[2] == "sync" and "--require-hashes" in args
        attempts.append(args[args.index("--default-index")+1])
        if len(attempts) == 1:
            assert heartbeat.wait(3)
            raise subprocess.CalledProcessError(1, "uv")

    monkeypatch.setattr(engine.launcher, "emit", emit)
    monkeypatch.setattr(engine.launcher, "ranked_sources", lambda *_: [
        (10, "阿里镜像", "https://a.example/"), (20, "清华镜像", "https://b.example/")])
    monkeypatch.setattr(type(runtime), "run", run)
    assert runtime.sync(updating=True)
    assert attempts == ["https://a.example/", "https://b.example/"]
    assert [s["percent"] for s in shown] == [56] + [58] * (len(shown) - 1)
    transfers = [s["transfer"] for s in shown if "transfer" in s]
    assert "received" not in transfers[0] and transfers[0]["source"] == "阿里镜像"
    assert transfers[-1]["index"] == transfers[-1]["count"] == 2
    assert transfers[-1]["source"] == "清华镜像" and transfers[-1]["retry"]


def test_windows_smoke_rejects_a_console_host_or_the_wrong_architecture(tmp_path):
    import struct

    host = tmp_path / "云异环 桌面验收.exe"
    image = bytearray(512)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 128)
    struct.pack_into("<4sH", image, 128, b"PE\0\0", 0x8664)
    struct.pack_into("<H", image, 128 + 24 + 68, 2)
    host.write_bytes(image)
    windows_smoke.verify_gui_binary(host)
    for offset, value in ((128 + 24 + 68, 3), (132, 0x14C)):
        broken = image.copy()
        struct.pack_into("<H", broken, offset, value)
        host.write_bytes(broken)
        with pytest.raises(ValueError, match="x64 Windows GUI"):
            windows_smoke.verify_gui_binary(host)


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.syspath_prepend(str(ENGINE))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    return SimpleNamespace(
        **{
            name: importlib.import_module(name)
            for name in ("launcher", "updates", "backend", "browser_cache")
        }
    )


def seed(source, *, extra=None):
    archive = source / "application.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for name in (
            "uv.lock",
            ".release_meta.json",
            "frontend/dist/index.html",
            "scripts/prepare_runtime.py",
            "src/cloud_nte/web/api.py",
        ):
            zip_file.writestr(name, "seed")
        if extra is not None:
            zip_file.writestr(extra, "bad")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (source / "application.sha256").write_text(digest, encoding="ascii")
    return archive


def test_seed_is_atomic_checked_and_never_downgrades_a_hot_update(engine, tmp_path):
    archive = seed(tmp_path)
    app = tmp_path / "app"
    archive.write_bytes(archive.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="校验"):
        engine.launcher.stage_seed(tmp_path, app)
    assert not app.exists()
    seed(tmp_path)
    engine.launcher.stage_seed(tmp_path, app)
    (app / ".release_meta.json").write_text("newer")
    archive.unlink()
    engine.launcher.stage_seed(tmp_path, app)
    assert (app / ".release_meta.json").read_text() == "newer"


def test_reinstall_upgrades_old_seed_offline_with_rollback_and_preserves_newer_code(
    engine, runtime, tmp_path, monkeypatch,
):
    from cloud_nte.updater.service import UpdaterService

    monkeypatch.setattr(engine.updates, "ENGINE", tmp_path)
    monkeypatch.setattr(engine.launcher.Runtime, "sync", lambda self, **_: True)
    monkeypatch.setattr(engine.updates, "emit", lambda *args, **kwargs: None)
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    dist = tmp_path / "dist"
    dist.mkdir()
    archive = dist / "application.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for name in ("pyproject.toml", "uv.lock", "src/cloud_nte/__init__.py",
                     "src/cloud_nte/cli.py", "src/cloud_nte/web/api.py"):
            package.writestr(name, "updated")
        package.writestr(".release_meta.json", '{"version":"1.0.2"}')
    meta = runtime.app / ".release_meta.json"
    meta.write_text('{"version":"1.0.1"}')
    updater = UpdaterService(runtime.app, tmp_path / "data")
    digest = archive.with_suffix(".sha256")
    digest.write_text("invalid")
    with pytest.raises(ValueError, match="校验"):
        engine.updates.upgrade_from_installer(runtime, updater)
    assert updater.current_version() == "1.0.1"
    digest.write_text(engine.launcher.file_sha(archive))
    assert engine.updates.upgrade_from_installer(runtime, updater)
    assert updater.current_version() == runtime.pending() == "1.0.2"
    assert (runtime.backup() / "uv.lock").read_text() == "v1"
    meta.write_text('{"version":"1.1.0"}')
    assert not engine.updates.upgrade_from_installer(runtime, updater)
    assert updater.current_version() == "1.1.0"


@pytest.mark.parametrize(
    "extra",
    [
        "../escape",
        "/absolute",
        "C:/windows",
        r"..\escape",
        "data/cloud-nte.db",
        ".data/foo",
        ".env",
        "profiles/first",
        ".venv/python",
        "symlink",
    ],
)
def test_seed_rejects_untrusted_paths_without_partial_install(engine, tmp_path, extra):
    if extra == "symlink":
        extra = zipfile.ZipInfo("link")
        extra.external_attr = (stat.S_IFLNK | 0o777) << 16
    app = tmp_path / "app"
    seed(tmp_path, extra=extra)
    with pytest.raises(ValueError, match="路径"):
        engine.launcher.stage_seed(tmp_path, app)
    assert not app.exists()
    assert not list(tmp_path.glob(".seed-*"))


@pytest.fixture
def runtime(engine, tmp_path, monkeypatch):
    work = tmp_path / "runtime"
    monkeypatch.delenv("CLOUD_NTE_DESKTOP_SOURCE", raising=False)
    for key, path in {
        "DESKTOP_RUNTIME": work,
        "RUNTIME_DIR": work / "assets",
        "DATA_DIR": tmp_path / "data",
        "DESKTOP_UV": tmp_path / "uv",
    }.items():
        monkeypatch.setenv("CLOUD_NTE_" + key, str(path))
    result = engine.launcher.Runtime.from_env()
    result.app.mkdir(parents=True)
    (result.app / "uv.lock").write_text("v1")
    return result


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("DATA_DIR", "runtime"),
        ("DATA_DIR", "runtime/app"),
        ("DATA_DIR", "runtime/assets"),
        ("DESKTOP_RUNTIME", "data/code"),
        ("RUNTIME_DIR", "runtime/app/inside"),
    ],
)
def test_desktop_refuses_overlapping_directories(engine, runtime, monkeypatch, key, bad):
    monkeypatch.setenv("CLOUD_NTE_" + key, str(runtime.work.parent / bad))
    with pytest.raises(ValueError) as error:
        engine.launcher.Runtime.from_env()
    assert str(runtime.work.parent / bad) in str(error.value)
    assert "取消设置 CLOUD_NTE_" in str(error.value)


def test_imported_data_conflict_identifies_both_paths(engine, runtime, monkeypatch):
    home = runtime.work.parent
    slot = home / ("data-" + "a" * 32)
    slot.mkdir()
    (home / ".active-data").write_text(slot.name, encoding="ascii")
    cache = slot / "浏览器"
    monkeypatch.setenv("CLOUD_NTE_RUNTIME_DIR", str(cache))
    with pytest.raises(ValueError, match="CLOUD_NTE_RUNTIME_DIR") as error:
        runtime.select_data(home, pending=False)
    assert f"「{slot}」" in str(error.value) and f"「{cache}」" in str(error.value)
    assert not cache.exists()


def test_pending_update_uses_the_previous_interpreter_even_if_new_lock_is_broken(runtime):
    previous = runtime.python
    previous.parent.mkdir(parents=True)
    previous.touch()
    backup = runtime.app / ".update_backup" / "v1"
    backup.mkdir(parents=True)
    (backup / ".backup_meta.json").write_text("{}")
    (runtime.app / "uv.lock").rename(backup / "uv.lock")
    state = runtime.app / ".update_state.json"
    state.write_text(json.dumps({"pending_version": "2", "backup_dir": str(backup)}))
    assert runtime.recovery_python() == previous
    (runtime.app / "uv.lock").write_text("v2")
    assert runtime.python != previous
    state.write_text(json.dumps({"pending_version": "2", "backup_dir": str(runtime.work)}))
    with pytest.raises(ValueError, match="备份"):
        runtime.recovery_python()


def test_interrupted_overlay_is_recovered_before_deps_and_assets(engine, runtime, monkeypatch):
    (runtime.app / ".release_meta.json").write_text("{}")
    (runtime.app / "frontend/dist").mkdir(parents=True)
    (runtime.app / "frontend/dist/index.html").touch()
    state = runtime.app / ".update_state.json"
    state.write_text(json.dumps({"pending_version": "2"}))
    record = []

    def child(_self, command):
        record.append(command)
        if command == "rollback":
            state.unlink()
        return 0

    monkeypatch.setattr(engine.launcher, "emit", lambda *args, **kwargs: None)
    monkeypatch.setattr(type(runtime), "child", child)
    monkeypatch.setattr(type(runtime), "sync", lambda *_a, **_kw: record.append("sync"))
    monkeypatch.setattr(type(runtime), "prepare_assets", lambda _: record.append("assets"))
    monkeypatch.setenv("PYTHONPATH", "")
    monkeypatch.setenv("CLOUD_NTE_FRONTEND_DIR", "")
    runtime.start()
    assert record == ["rollback", "sync", "sync", "assets", "serve"]


def test_chrome_rejects_modified_mirror_and_falls_back(engine, tmp_path, monkeypatch):
    browser = engine.browser_cache
    content = b"verified"
    monkeypatch.setattr(
        browser, "CHROME_SHA256", {"1": {"mac-x64": hashlib.sha256(content).hexdigest()}}
    )
    monkeypatch.setattr(
        browser,
        "ranked_sources",
        lambda *_: [(1, "mirror", browser.MIRROR), (2, "official", browser.GOOGLE)],
    )
    events = []
    monkeypatch.setattr(engine.launcher, "emit", lambda event, **row: events.append(row))
    from io import BytesIO

    def download(url, **kwargs):
        body = BytesIO(b"modified" if url.startswith(browser.MIRROR) else content)
        body.url = url
        body.headers = {}
        return body

    monkeypatch.setattr(browser.urllib.request, "urlopen", download)
    output = tmp_path / "chrome.zip"
    browser.download_chrome(browser.GOOGLE + "1/mac-x64/demo.zip", output)
    assert output.read_bytes() == content
    starts = [e["transfer"] for e in events if e.get("transfer", {}).get("received") == 0]
    assert [t["source"] for t in starts] == ["mirror", "official"]
    assert starts[1]["reason"] == "校验失败" and starts[1]["retry"]
    assert events[-1]["message"] == "正在解压浏览器"
    with pytest.raises(ValueError):
        browser.download_chrome("file:///demo.zip", output)


def test_truncated_chrome_download_retries_once_and_never_installs_partial_bytes(
    engine,
    tmp_path,
    monkeypatch,
):
    from io import BytesIO

    browser = engine.browser_cache
    monkeypatch.setattr(browser, "ranked_sources", lambda *_: [(10, "Google", browser.GOOGLE)])
    monkeypatch.setattr(engine.launcher, "emit", lambda *_args, **_fields: None)
    attempts = []

    def interrupted(url, **kwargs):
        attempts.append(url)
        body = BytesIO(b"truncated")
        body.url = url
        body.headers = {"Content-Length": "1000"}
        return body

    monkeypatch.setattr(browser.urllib.request, "urlopen", interrupted)
    output = tmp_path / "chrome.zip"
    with pytest.raises(ValueError):
        browser.download_chrome(browser.GOOGLE + "1/mac-x64/demo.zip", output)
    assert len(attempts) == 2
    assert not output.exists()


@pytest.mark.parametrize("stage", ["browser", "ocr"])
def test_chrome_and_ocr_report_bytes_without_content_length(engine, tmp_path, monkeypatch, stage):
    from io import BytesIO

    lines = []
    now = 0.
    browser = engine.browser_cache
    monkeypatch.setattr(engine.launcher, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(engine.launcher, "emit", lambda event, **fields: lines.append(fields))
    monkeypatch.setattr(browser, "ranked_sources", lambda *_: [(10, "Google", browser.GOOGLE)])

    class Body(BytesIO):
        url = "https://example.com/file"
        headers = {}

        def read1(self, _):
            nonlocal now
            now += .5
            return self.read(10_000)

    data = b"x" * 50_000
    monkeypatch.setattr(browser.urllib.request, "urlopen", lambda *a, **kw: Body(data))
    path = tmp_path / "asset"
    if stage == "browser":
        browser.download_chrome(browser.GOOGLE + "unknown/win64/chrome.zip", path)
    else:
        browser.download_model(Body.url, path, 2, 3)
    assert path.read_bytes() == data
    events = [row["transfer"] for row in lines if "transfer" in row]
    assert events[0]["stage"] == stage and events[0]["received"] == 0
    assert events[2]["bytes_per_second"] == 20_000 and events[2]["total"] == 0
    assert events[-1]["received"] == len(data)
    assert max(row["percent"] for row in lines) == (78 if stage == "browser" else 85)


def test_model_download_verifies_registry_hashes_and_keeps_valid_cache(tmp_path, monkeypatch):
    pytest.importorskip("rapidocr")
    from rapidocr.inference_engine.base import InferSession

    from scripts import prepare_runtime

    calls = []
    valid = b"checked model"

    def resolve(info):
        name = info.task_type.value
        assert info.ocr_version.value == "PP-OCRv4"
        return {"model_dir": f"https://example.org/{name}.onnx",
                "SHA256": hashlib.sha256(valid).hexdigest()}

    def download(url, path, number, count):
        calls.append((number, count))
        assert path.name == url.rsplit("/", 1)[-1]
        path.write_bytes(valid)

    monkeypatch.setattr(InferSession, "get_model_url", resolve)
    prepare_runtime.models(tmp_path, download=download)
    prepare_runtime.models(tmp_path, download=download)
    assert calls == [(1, 3), (2, 3), (3, 3)]
    models = tmp_path / "models"
    assert len(list(models.glob("*.onnx"))) == 3
    bad = next(models.glob("*.onnx"))
    bad.write_bytes(b"old")
    with pytest.raises(ValueError, match="校验失败"):
        prepare_runtime.models(tmp_path, download=lambda _, path, *args: path.write_bytes(b"wrong"))
    assert bad.read_bytes() == b"old" and len(list(models.iterdir())) == 3


def test_new_launcher_accepts_model_script_without_callback(engine, runtime, monkeypatch):
    calls = []

    def main():
        calls.append(True)

    monkeypatch.setitem(sys.modules, "prepare_runtime", SimpleNamespace(main=main))
    monkeypatch.setattr(sys, "argv", [])
    monkeypatch.setattr(sys, "path", list(sys.path))
    engine.browser_cache.prepare_models(runtime)
    assert calls == [True]
    assert "--models-only" in sys.argv


def test_shutdown_reaps_only_owned_processes(engine):
    import psutil

    sleep = [sys.executable, "-c", "import time;time.sleep(20)"]
    owned, foreign = (subprocess.Popen(sleep) for _ in range(2))
    try:
        engine.backend.stop_owned([psutil.Process(owned.pid)])
        assert owned.wait(timeout=2) is not None
        assert foreign.poll() is None
    finally:
        for proc in (owned, foreign):
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


def test_shell_update_advisory_is_bounded_and_numeric_only(engine, monkeypatch):
    from io import BytesIO

    monkeypatch.setenv("CLOUD_NTE_DESKTOP_VERSION", "1.0.1")
    for raw, expected in [
        (b'{"version":"1.0.2","url":"file:///bad"}', "1.0.2"),
        (b'{"version":"1.0.1"}', None),
        (b'{"version":"2.0.0;bad"}', None),
        (b'{"version":"2.0.0"}' + b" " * 4096, None),
        (b"{}", None),
    ]:
        monkeypatch.setattr(engine.updates.urllib.request, "urlopen", lambda *a, **k: BytesIO(raw))
        assert engine.updates.shell_update() == expected


def test_private_socket_falls_back_without_attaching_to_someone_else(engine):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        port = other.getsockname()[1]
        settings = Settings(port=port, host="127.0.0.1")
        with engine.backend.listen(settings) as chosen:
            assert chosen.getsockname() == ("127.0.0.1", settings.port)
            assert settings.port != port
    with pytest.raises(ValueError, match="局域网"):
        engine.backend.listen(Settings(host="0.0.0.0", port=0, auth_password=None, auth_token=None))
    lan = Settings(host="0.0.0.0", port=0, auth_token="test-only-token")
    with engine.backend.listen(lan):
        assert lan.auth_enabled


@pytest.mark.parametrize("action", ["apply", "quit"])
async def test_drain_rechecks_active_jobs_and_fences_mutating_requests(
    engine,
    runtime,
    app,
    monkeypatch,
    action,
):
    events = []
    backend = engine.backend
    monkeypatch.setattr(backend, "emit", lambda kind, **kwargs: events.append(kind))
    monkeypatch.setattr(backend, "update_busy_reason", lambda _: None)
    monkeypatch.setattr(backend.psutil, "Process", lambda: SimpleNamespace(children=lambda **_: []))
    paused = []
    controller = app.state.controller = SimpleNamespace(
        taygedo=SimpleNamespace(active=True),
        tick_lock=asyncio.Lock(),
        scheduler=SimpleNamespace(running=True, pause=lambda: paused.append(1)),
    )
    server = SimpleNamespace(should_exit=False)
    session = backend.DesktopSession(runtime, app, server)
    if action == "apply":
        response = session.queue_update(session.updater)
        assert response.action == "queued"
        with pytest.raises(HTTPException):
            session.queue_update(SimpleNamespace(mode="git"))
    else:
        session.commands.put("quit")
        await session.tick()
        assert "confirm_quit" in events
        assert session.intent is None
        session.commands.put("quit-idle")
    await session.tick()
    assert events[-1] == ("waiting_update" if action == "apply" else "waiting_quit")
    assert not server.should_exit and not paused
    controller.taygedo.active = False
    async with controller.tick_lock:
        pending = asyncio.create_task(session.tick())
        await asyncio.sleep(0)
        assert not pending.done()
        controller.taygedo.active = True
    await pending
    assert not server.should_exit
    controller.taygedo.active = False
    await session.tick()
    assert paused == [1] and server.should_exit
    assert events[-1] == ("updating" if action == "apply" else "closing")
    assert (await session.guard(SimpleNamespace(method="POST"), None)).status_code == 503


@pytest.mark.parametrize("action", ["quit", "parent-gone", "quit-now", "recovery", "dispatch"])
def test_real_health_diagnostics_and_private_shutdown(tmp_path, action):
    web = tmp_path / "ui"
    web.mkdir()
    (web / "index.html").write_text("offline")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUD_NTE_")}
    env.update(
        CLOUD_NTE_DESKTOP_SOURCE=str(ROOT),
        CLOUD_NTE_DESKTOP_UV=str(tmp_path / "uv"),
        CLOUD_NTE_DESKTOP_RUNTIME=str(tmp_path / "runtime"),
        CLOUD_NTE_DATA_DIR=str(tmp_path / "data"),
        CLOUD_NTE_RUNTIME_DIR=str(tmp_path / "assets"),
        CLOUD_NTE_FRONTEND_DIR=str(web),
        CLOUD_NTE_RUNTIME="git",
        CLOUD_NTE_SCHEDULER_ENABLED="1" if action in {"recovery", "dispatch"} else "0",
        CLOUD_NTE_PORT="0",
        CLOUD_NTE_AUTO_UPDATE="0",
        CLOUD_NTE_AUTH_ENABLED="0",
    )
    settings = Settings(data_dir=tmp_path / "data", runtime_dir=tmp_path / "assets")
    marker = settings.data_dir / ".force-quit"
    if action in {"quit-now", "recovery", "dispatch"}:
        settings.prepare()
        engine, sessions = make_database(settings.database_url)
        with sessions.begin() as db:
            db.add(AppPreference(key="remote_catalog", value={"auto_sync": False}))
            account = Account(name="离线测试")
            db.add(account)
            db.flush()
            run = Run(account_id=account.id, task_id="login", params={}, status="queued")
            db.add(run)
            db.flush()
            run_id = run.id
            if action == "dispatch":
                # Fail before navigation even if the host has a system Chromium.
                (settings.data_dir / "profiles" / account.id).touch()
        engine.dispose()
        if action == "recovery":
            marker.touch()
    with subprocess.Popen(
        [sys.executable, "-I", "-B", "-u", "-X", "utf8", ENGINE / "launcher.py", "serve"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        events = queue.Queue()
        threading.Thread(
            target=lambda: [events.put(line) for line in child.stdout],
            daemon=True,
        ).start()
        try:
            event = json.loads(events.get(timeout=40).removeprefix("@cloud-nte "))
            assert event["event"] == "ready" and event["pid"] == child.pid
            port = event["port"]
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                assert client.get("/api/v1/health").json()["version"] == __version__
                assert client.get("/api/v1/diagnostics").json()["scheduler_running"] == (
                    action in {"recovery", "dispatch"}
                )
                assert client.get("/").text == "offline"
                assert client.post("/api/v1/system/update/apply").status_code == 409
                # The static fallback has a GET route, but no native control endpoint.
                assert client.post("/api/v1/shutdown").status_code in {404, 405}
                if action in {"dispatch", "recovery"}:
                    path = "/api/v1/runs/" + run_id
                    end = time.monotonic() + 30
                    while time.monotonic() < end:
                        detail = client.get(path).json()
                        if detail["status"] not in ("queued", "running"):
                            break
                        time.sleep(.1)
                    if action == "recovery":
                        assert detail["status"] == "cancelled" and detail["started_at"] is None
                        assert not marker.exists()
                    else:
                        assert detail["status"] == "failed"
                        assert detail["result"]["code"] in ("runtime_missing", "browser_start")
                        items = client.get(path + "/event-page?channel=execution").json()["items"]
                        assert any("正在启动浏览器" in item["message"] for item in items)
                        assert items[-1]["level"] == "error"
            if action == "quit-now":
                for command, expected in (("quit", "confirm_quit"), ("quit-idle", "waiting_quit")):
                    child.stdin.write(command + "\n")
                    child.stdin.flush()
                    while True:
                        response = json.loads(events.get(timeout=5).removeprefix("@cloud-nte "))
                        if response["event"] == expected:
                            break
                marker.touch()
            if action != "parent-gone":
                child.stdin.write("quit-now\n" if action == "quit-now" else "quit\n")
                child.stdin.flush()
            else:
                child.stdin.close()
            assert child.wait(timeout=20) == 0
        finally:
            if child.poll() is None:
                child.kill()
    with socket.socket() as test:
        assert test.connect_ex(("127.0.0.1", port)) != 0
    if action == "quit-now":
        assert not marker.exists()
        engine, sessions = make_database(settings.database_url)
        with sessions() as db:
            assert db.get(Run, run_id).status == "cancelled"
        engine.dispose()


def test_desktop_resources_and_release_indexes_are_independent(tmp_path):
    assert set(prepare.WHEELS) == set(release_assets.TARGETS)
    config = json.loads((ROOT / "desktop/tauri.conf.json").read_bytes())
    assert config["app"]["security"]["capabilities"] == [
        {"identifier": "bootstrap", "windows": ["main"], "local": True, "permissions": []}
    ]
    assert config["bundle"]["resources"] == {"resources/": "engine/"}
    for icon in config["bundle"]["icon"]:
        assert (ROOT / "desktop" / icon).is_file()
    for name in ("windows", "macos", "linux"):
        assert (
            len(
                json.loads((ROOT / f"desktop/tauri.{name}.conf.json").read_bytes())["bundle"][
                    "targets"
                ]
            )
            == 2
        )
    for platform, formats in release_assets.TARGETS.values():
        for ext in formats:
            filename = f"Cloud-NTE-{release_assets.SHELL_VERSION}-{platform}.{ext}"
            (tmp_path / (filename + ".zip" if ext == "app" else filename)).write_bytes(b"bundle")
    release_assets.index(tmp_path, "v0.1.5.8", "a" * 40)
    assert not (tmp_path / "latest.json").exists()
    assert not (tmp_path / "SHA256SUMS.txt").exists()
    meta = json.loads((tmp_path / "desktop-latest.json").read_bytes())
    assert len(meta["files"]) == 8 and meta["version"] == release_assets.SHELL_VERSION
    for line in (tmp_path / "desktop-SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split("  ")
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    preview = f"desktop-v{release_assets.SHELL_VERSION}-preview.1"
    release_assets.index(tmp_path, preview, "a" * 40)
    assert json.loads((tmp_path / "desktop-latest.json").read_bytes())["tag"] == preview
    for invalid in ("v0.1.5.9-desktop.1", "desktop-v0.0.0-preview.1", "latest", preview + "/bad"):
        with pytest.raises(ValueError):
            release_assets.index(tmp_path, invalid, "a" * 40)
    (tmp_path / meta["files"][0]).unlink()
    with pytest.raises(ValueError):
        release_assets.index(tmp_path, "v0.1.5.8", "a" * 40)
