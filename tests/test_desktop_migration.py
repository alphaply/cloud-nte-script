"""All profiles and accounts in these tests are disposable local fixtures."""

import asyncio
import hashlib
import importlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock

from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, Schedule
from desktop.resources import migration


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "旧目录 有空格" / ".data"
    folder.mkdir(parents=True)
    engine, sessions = make_database(f"sqlite:///{folder / 'cloud-nte.db'}")
    with sessions.begin() as db:
        account = Account(name="离线迁移测试")
        db.add(account)
        db.flush()
        db.add(Schedule(account_id=account.id, cron="5 18 * * *", task_id="cloud_time"))
    engine.dispose()
    profile = folder / "profiles" / account.id / "Default"
    profile.mkdir(parents=True)
    (profile / "Cookies").write_bytes(b"mock only")
    (folder / "taygedo-secret.key").write_bytes(b"fake key")
    (folder / "admin-token").write_bytes(b"fake token")
    (folder / ".env").write_bytes(b"do not load this")
    (folder / "artifacts").mkdir()
    (folder / "artifacts" / "capture.png").write_bytes(b"legacy screenshot")
    return folder


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "桌面数据"
    (root / "data").mkdir(parents=True)
    (root / "data" / "cloud-nte.db").write_bytes(b"keep active data")
    return root


def stage(source, home):
    return migration.stage(source, home, home / "runtime", home / "runtime/assets")


def checksums(folder):
    return {
        p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


def test_copy_uses_wal_and_preserves_source_and_active_data(source, home):
    with sqlite3.connect(source / "cloud-nte.db") as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE accounts SET name='最后提交的变更'")
        db.commit()
        assert (source / "cloud-nte.db-wal").stat().st_size > 0
        before = checksums(source)
        dest = stage(source, home)
        assert checksums(source) == before
    db.close()
    assert migration.active_data(home) == home / "data"
    assert migration.active_data(home, ".pending-data") == dest
    with sqlite3.connect(dest / "cloud-nte.db") as db:
        assert db.execute("SELECT name FROM accounts").fetchone()[0] == "最后提交的变更"
        assert db.execute("SELECT cron FROM schedules").fetchone()[0] == "5 18 * * *"
    db.close()
    assert checksums(dest / "profiles") == checksums(source / "profiles")
    assert (dest / "admin-token").read_bytes() == b"fake token"
    assert (dest / "taygedo-secret.key").read_bytes() == b"fake key"
    assert not (dest / ".env").exists() and not (dest / "artifacts").exists()
    assert not (dest / ".controller.lock").exists()
    if os.name != "nt":
        assert dest.stat().st_mode & 0o077 == 0
        assert (dest / "admin-token").stat().st_mode & 0o077 == 0
    migration.activate(home, dest)
    assert migration.active_data(home) == dest and not (home / ".pending-data").exists()
    another = stage(source, home)
    assert another != dest and migration.active_data(home) == dest
    assert (home / "data" / "cloud-nte.db").read_bytes() == b"keep active data"
    with pytest.raises(ValueError):
        migration.activate(home, dest)
    assert migration.active_data(home) == dest


@pytest.mark.parametrize("kind", [".controller.lock", ".inspection.lock", "profiles/test.lock"])
def test_rejects_service_or_profile_in_use(source, home, kind):
    with FileLock(source / kind):
        with pytest.raises(ValueError, match="仍在使用"):
            stage(source, home)
    assert not list(home.glob("data-*")) and not (home / ".pending-data").exists()


@pytest.mark.parametrize(
    "kind", ["pending", "unknown", "corrupt", "link", "singleton", "journal", "traversal"]
)
def test_unsafe_copy_does_not_activate_partial_directory(source, home, kind):
    path = source / "cloud-nte.db"
    if kind == "pending":
        with sqlite3.connect(path) as db:
            db.execute("""INSERT INTO runs (id, account_id, task_id, params, config_snapshot, status, source,
                       cancel_requested, created_at)
                       SELECT 'test', id, 'cloud_time', '{}', '{}', 'queued', 'manual', 0, 0 FROM accounts""")
        db.close()
    elif kind == "unknown":
        path.unlink()
        sqlite3.connect(path).close()
    elif kind == "corrupt":
        path.write_bytes(b"not a database")
    elif kind == "link":
        try:
            (source / "profiles" / "nested").symlink_to(home, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks not permitted")
    elif kind == "singleton":
        (source / "profiles" / "SingletonLock").touch()
    elif kind == "journal":
        (source / "cloud-nte.db-journal").touch()
    else:
        with sqlite3.connect(path) as db:
            db.execute("UPDATE accounts SET id='../escape'")
        db.close()
    before = checksums(source)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        stage(source, home)
    assert before == checksums(source)
    assert migration.active_data(home) == home / "data"
    assert not list(home.glob("data-*")) and not (home / ".pending-data").exists()


def test_rejects_overlapping_paths_and_forged_slots(source, home):
    with pytest.raises(ValueError):
        stage(Path(".data"), home)
    for work in (source, source / "runtime"):
        with pytest.raises(ValueError, match="分开") as error:
            migration.stage(source, home, work, home / "assets")
        assert f"「{source}」" in str(error.value) and f"「{work}」" in str(error.value)
    with pytest.raises(ValueError, match="分开") as error:
        migration.stage(source, source, home / "runtime", home / "assets")
    assert f"「{source}」" in str(error.value) and "选择副本导入" in str(error.value)
    (home / ".active-data").write_text("../../other")
    with pytest.raises(ValueError):
        migration.active_data(home)


@pytest.fixture
def desktop_engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(migration.__file__).parent))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    return importlib.import_module("backend"), importlib.import_module("launcher")


async def test_tray_import_is_private_fenced_and_restarts_only_when_idle(
    desktop_engine,
    monkeypatch,
    app,
    source,
    home,
):
    backend, launcher = desktop_engine
    events = []
    monkeypatch.setenv("CLOUD_NTE_DESKTOP_IMPORT_HOME", str(home))
    monkeypatch.setattr(backend, "emit", lambda name, **kwargs: events.append(name))
    monkeypatch.setattr(backend, "update_busy_reason", lambda _: None)
    monkeypatch.setattr(backend.psutil, "Process", lambda: SimpleNamespace(children=lambda **_: []))
    controller = app.state.controller = SimpleNamespace(
        taygedo=SimpleNamespace(active=True),
        tick_lock=asyncio.Lock(),
        maintenance_lock=asyncio.Lock(),
        scheduler=SimpleNamespace(running=False),
    )
    runtime = SimpleNamespace(
        app=home / "runtime/app", work=home / "runtime", assets=home / "runtime/assets", dev=False
    )
    server = SimpleNamespace(should_exit=False)
    session = backend.DesktopSession(runtime, app, server)
    assert not any("import-data" in path for path in app.openapi()["paths"])
    command = "import " + json.dumps(str(source), ensure_ascii=False)
    session.commands.put(command)
    await session.tick()
    assert events == ["problem"] and not server.should_exit
    controller.taygedo.active = False
    session.commands.put("import " + json.dumps(str(home / "invalid")))
    await session.tick()
    assert events[-2:] == ["ready", "problem"] and not server.should_exit
    assert not controller.taygedo.maintenance
    session.commands.put(command)
    await session.tick()
    assert session.intent == launcher.IMPORT and server.should_exit
    assert events[-1] == "importing" and controller.taygedo.maintenance
    assert migration.active_data(home) == home / "data"


async def test_import_ready_does_not_block_the_native_window(
    desktop_engine, monkeypatch, app, home
):
    backend, _ = desktop_engine
    events = []
    monkeypatch.setattr(backend, "emit", lambda name, **kwargs: events.append((name, kwargs)))
    monkeypatch.setattr(backend, "update_busy_reason", lambda _: None)
    app.state.controller = SimpleNamespace(taygedo=SimpleNamespace(active=False))
    session = backend.DesktopSession(SimpleNamespace(app=home, dev=True), app, None)
    session.ready(imported=True)
    await session.tick()
    assert [event for event, _ in events] == ["ready"]
    assert events[0][1]["imported"] is True
    assert "已导入" in events[0][1]["message"]


def test_failed_start_reverts_without_replaying_cli_import(
    desktop_engine, source, home, monkeypatch
):
    _, launcher = desktop_engine
    work, repo = home / "runtime", home / "source"
    (repo / "frontend/dist").mkdir(parents=True)
    (repo / "frontend/dist/index.html").touch()
    for key, value in {
        "CLOUD_NTE_DESKTOP_IMPORT_HOME": home,
        "CLOUD_NTE_DESKTOP_IMPORT_SOURCE": source,
        "CLOUD_NTE_DESKTOP_SOURCE": repo,
        "CLOUD_NTE_DESKTOP_RUNTIME": work,
        "CLOUD_NTE_DESKTOP_UV": work / "uv",
        "CLOUD_NTE_RUNTIME_DIR": work / "assets",
        "CLOUD_NTE_DATA_DIR": home / "data",
        "CLOUD_NTE_FRONTEND_DIR": repo,
        "PYTHONPATH": "",
    }.items():
        monkeypatch.setenv(key, str(value))
    starts = []

    def child(self, mode):
        assert mode == "serve"
        starts.append(Path(os.environ["CLOUD_NTE_DATA_DIR"]))
        return 1 if len(starts) == 1 else 0

    monkeypatch.setattr(launcher.Runtime, "child", child)
    monkeypatch.setattr(launcher.Runtime, "prepare_assets", lambda _: None)
    monkeypatch.setattr(launcher.Runtime, "sync", lambda *_, **kwargs: None)
    monkeypatch.setattr(launcher, "emit", lambda *_args, **_kwargs: None)
    launcher.Runtime.from_env().start()
    assert len(starts) == 2 and starts[0] != starts[1] == home / "data"
    assert migration.active_data(home) == home / "data"
    assert "CLOUD_NTE_DESKTOP_PENDING" not in os.environ
