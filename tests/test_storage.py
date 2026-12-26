import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import pytest
from sqlalchemy import event, select

from cloud_nte.core.models import Account, NotificationDelivery, Run, RunEvent, Schedule
from cloud_nte.orchestration.inspection_cache import InspectionCache
from cloud_nte.orchestration.storage_files import UV_TAG
from cloud_nte.taygedo.service import Busy
from cloud_nte.web import storage
from cloud_nte.web.cloud_queue import QUEUE_EVENT

BASE = "/api/v1/system/storage"


def put(path, content=b"test"):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(content)
    return path


def preview(client, *categories):
    response = client.post(BASE + "/preview", json={"categories": categories or ["diagnostics"]})
    assert response.status_code == 200, response.text
    return response.json()


def clear(client, item, confirm=True):
    return client.post(BASE + "/cleanup", json={"confirm": confirm, "token": item["token"]})


def test_only_generated_files_and_verified_cache_are_selected(client, app, settings, tmp_path):
    data, work = settings.data_dir, tmp_path / "runtime"
    app.state.desktop_runtime = work
    inspection = data / "game-inspection"
    artifacts = data / "artifacts"
    cache = work / "uv-cache"
    protected = [
        put(data / "profiles" / "user" / "Cookies", b"account-cookie"),
        put(data / "taygedo-secret.key"),
        put(data / "logs" / "desktop.log"),
        put(artifacts / "user.png"),
        put(artifacts / ("1" * 32 + ".png")),
        put(artifacts / ("1" * 32 + ".png.keep")),
        put(inspection / "manual.png"),
        put(inspection / "recordings" / "mine" / "run.webm"),
        put(inspection / "archive-x" / "a.webm"),
        put(inspection / "clip.webm"),
        put(inspection / "proof.md", b"[proof](clip.webm)"),
        put(inspection / "guard" / ".keep"),
        put(inspection / "guard" / "capture.webm"),
        put(work / "envs" / "live" / "python"),
        put(work / "app" / ".update_backup" / "data"),
        put(work / "assets" / "chrome.zip"),
        put(cache / "CACHEDIR.TAG", UV_TAG),
        put(cache / "custom" / "mine"),
        data / "admin-token",
    ]
    candidates = [
        put(artifacts / ("2" * 32 + ".webm")),
        put(artifacts / ("3" * 32 + "_end.png")),
        put(inspection / "world.png"),
        put(inspection / "capture.webm"),
        put(data / "logs" / "desktop.previous.log"),
        put(cache / "archive-v0" / "hash" / "wheel"),
        put(work / "app" / ".update-dl-12345678" / "application.zip"),
        put(work / "assets" / ".chrome-download-abc12345" / "chrome.zip"),
    ]
    tracked = InspectionCache(inspection, 1)
    tracked.remember("world.png")
    tracked.close()
    original = [file.read_bytes() for file in protected]
    usage = client.get(BASE).json()
    assert usage["managed"] and not usage["busy_reason"]
    assert usage["diagnostics"] == {"count": 5, "size_bytes": 20, "reclaimable_bytes": 20}
    assert usage["downloads"] == {"count": 3, "size_bytes": 12, "reclaimable_bytes": 12}
    assert usage["protected"]["size_bytes"] > 1000
    assert usage["protected"]["reclaimable_bytes"] == 0
    assert "account-cookie" not in str(usage) and str(tmp_path) not in str(usage)
    item = preview(client, "diagnostics", "downloads")
    assert item["estimated_bytes"] == 32 and item["files"] == 8
    assert clear(client, item, False).status_code == 422
    assert clear(client, item, "yes").status_code == 422
    assert all(file.is_file() for file in candidates)
    result = clear(client, item)
    assert result.status_code == 200 and result.json()["released_bytes"] == 32
    assert clear(client, item).status_code == 409
    assert not any(file.exists() for file in candidates)
    assert original == [file.read_bytes() for file in protected]
    assert client.get(BASE).json()["diagnostics"]["count"] == 0


def test_history_vacuum_keeps_account_schedule_dedupe_and_pending_delivery(client, app, account):
    with app.state.sessions.begin() as db:
        schedule = Schedule(account_id=account["id"], task_id="cloud_time", cron="0 8 * * *")
        run = Run(
            account_id=account["id"],
            status="succeeded",
            task_id="cloud_time",
            params={"large": "p" * 120000},
            result={"state": "ok"},
            dedupe_key="keep",
            config_snapshot={"diagnostics": {"save_logs": True}, "plan": {"name": "keep"}},
        )
        pending = Run(
            account_id=account["id"],
            status="failed",
            task_id="cloud_time",
            result={"data": "unsent"},
        )
        db.add_all([run, schedule, pending])
        db.flush()
        db.add_all(
            [
                RunEvent(run_id=run.id, message="discard"),
                RunEvent(run_id=run.id, message=QUEUE_EVENT),
                RunEvent(run_id=run.id, message="receipt", details={"reward_submission": True}),
                RunEvent(run_id=pending.id, message="unsent"),
                NotificationDelivery(
                    run_id=pending.id, channel="a", revision="r", status="pending"
                ),
            ]
        )
    statements = []
    event.listen(
        app.state.sessions.kw["bind"],
        "before_cursor_execute",
        lambda c, cur, stmt, *args: statements.append(stmt),
    )
    item = preview(client, "history")
    assert item["estimated_bytes"] > 120000 and item["history_count"] == 1
    assert not any(q.startswith(("UPDATE", "DELETE", "VACUUM")) for q in statements)
    result = clear(client, item)
    assert result.json()["compacted"] and "VACUUM" in statements
    with app.state.sessions() as db:
        assert db.get(Account, account["id"]).name == account["name"]
        assert db.get(Schedule, schedule.id).cron == schedule.cron
        kept = db.get(Run, run.id)
        assert kept.dedupe_key == "keep" and kept.plan_name == "keep" and kept.result_purged_at
        assert kept.result is None and kept.params == {}
        assert db.get(Run, pending.id).result == {"data": "unsent"}
        assert set(db.scalars(select(RunEvent.message))) == {"unsent", "receipt", QUEUE_EVENT}
    assert client.get(BASE).json()["history"]["count"] == 0


@pytest.mark.parametrize("kind", ["queued", "running", "worker", "inspection", "signin"])
def test_busy_blocks_both_preview_and_already_confirmed_token(kind, app, client, account, settings):
    file = put(settings.data_dir / "artifacts" / ("a" * 32 + ".png"))
    item = preview(client)
    ctl = app.state.controller
    if kind in ("queued", "running"):
        with app.state.sessions.begin() as db:
            db.add(Run(account_id=account["id"], task_id="cloud_time", status=kind))
    elif kind == "worker":
        ctl.workers["active"] = {}
    elif kind == "inspection":
        ctl.inspection.active = object()
    else:
        ctl.taygedo.active.add("busy")
    try:
        assert client.get(BASE).json()["busy_reason"]
        assert (
            client.post(BASE + "/preview", json={"categories": ["diagnostics"]}).status_code == 409
        )
        assert clear(client, item).status_code == 409
        assert file.read_bytes() == b"test"
    finally:
        ctl.workers.clear()
        ctl.inspection.active = None
        ctl.taygedo.active.clear()


def test_reject_changed_files_and_expired_preview(client, settings, monkeypatch):
    file = put(settings.data_dir / "artifacts" / ("f" * 32 + ".png"))
    item = preview(client)
    put(file, b"replaced")
    assert clear(client, item).status_code == 409
    item = preview(client)
    monkeypatch.setattr(storage, "time", type("Time", (), {"monotonic": lambda: float("inf")}))
    assert clear(client, item).status_code == 409 and file.read_bytes() == b"replaced"


def test_skip_links_and_unknown_unmanaged_locations(client, settings, app, tmp_path):
    protected = put(settings.data_dir / "profiles" / "Cookies")
    link = settings.data_dir / "artifacts" / ("a" * 32 + ".png")
    try:
        link.symlink_to(protected)
        (settings.data_dir / "game-inspection").symlink_to(
            protected.parent, target_is_directory=True
        )
    except OSError:
        pytest.skip("No permission to create symbolic links")
    work = tmp_path / "work"
    cache = put(work / "uv-cache" / "archive-v0" / "entry")
    put(work / "uv-cache" / "CACHEDIR.TAG", UV_TAG)
    assert not client.get(BASE).json()["managed"]
    assert preview(client, "diagnostics", "downloads")["files"] == 0
    app.state.desktop_runtime = work
    (cache.parent / "user").symlink_to(protected.parent, target_is_directory=True)
    assert clear(client, preview(client, "diagnostics", "downloads")).status_code == 200
    assert protected.exists() and link.is_symlink() and not cache.exists()


def test_mutating_requests_and_scheduled_signin_fenced_during_cleanup(
    client, app, monkeypatch, account
):
    entered, release = threading.Event(), threading.Event()
    original = storage.cleanup

    def waiting(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(storage, "cleanup", waiting)
    item = preview(client)
    with ThreadPoolExecutor() as pool:
        task = pool.submit(clear, client, item)
        assert entered.wait(5)
        try:
            assert (
                client.post(
                    "/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"}
                ).status_code
                == 409
            )
            with pytest.raises(Busy), app.state.controller.taygedo.reserve("test"):
                pytest.fail("sign-in during cleanup")
            assert client.get("/api/v1/health").status_code == 200
        finally:
            release.set()
        assert task.result().status_code == 200
    assert not app.state.controller.taygedo.maintenance


def test_reject_protected_paths_and_account_share(client, account):
    for data in [
        {"categories": ["protected"]},
        {"categories": ["history"], "path": "../"},
        {"categories": []},
        {"categories": ["diagnostics", "diagnostics"]},
    ]:
        assert client.post(BASE + "/preview", json=data).status_code == 422
    assert client.post(BASE + "/cleanup", json={"confirm": True}).status_code == 422
    link = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    token = urlparse(link["url"]).fragment.removeprefix("key=")
    client.post(f"/api/v1/shares/{link['id']}/session", json={"token": token})
    url = f"/api/v1/s/{link['id']}/system/storage"
    assert client.get(url).status_code == 403
    assert client.post(url + "/preview", json={"categories": ["history"]}).status_code == 403


def test_cache_respects_uv_hardlinks_keep_markers_and_unverified_buckets(client, app, tmp_path):
    work = tmp_path / "work"
    app.state.desktop_runtime = work
    cache = work / "uv-cache"
    managed = put(cache / "archive-v0" / "package" / "shared.py")
    package = work / "envs" / "active" / "shared.py"
    package.parent.mkdir(parents=True)
    package.hardlink_to(managed)
    put(cache / "CACHEDIR.TAG", b"unknown")
    assert preview(client, "downloads")["files"] == 0
    put(cache / "CACHEDIR.TAG", UV_TAG)
    keep = put(cache / "simple-v28" / ".keep")
    other = put(cache / "simple-v28" / "held")
    item = preview(client, "downloads")
    assert item["files"] == 1 and item["estimated_bytes"] == 0
    assert clear(client, item).json()["removed_files"] == 1
    assert package.read_bytes() == b"test" and keep.exists() and other.exists()
    assert not managed.exists()


def test_only_uv_pointers_into_own_archive_are_removed(client, app, tmp_path):
    work = tmp_path / "work"
    app.state.desktop_runtime = work
    cache = work / "uv-cache"
    put(cache / "CACHEDIR.TAG", UV_TAG)
    entry = put(cache / "archive-v0" / "package" / "file")
    pointer = cache / "wheels-v8" / "pypi" / "wheel"
    pointer.parent.mkdir(parents=True)
    unknown = pointer.with_name("unrelated")
    outside = put(tmp_path / "keep" / "file")
    try:
        pointer.symlink_to(entry.parent, target_is_directory=True)
        unknown.symlink_to(outside.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted")
    assert clear(client, preview(client, "downloads")).json()["removed_files"] == 2
    assert not pointer.is_symlink() and not entry.exists()
    assert unknown.is_symlink() and outside.read_bytes() == b"test"
