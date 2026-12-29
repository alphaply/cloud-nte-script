import json
import os
import queue
import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select

from cloud_nte.core import models
from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, AppPreference, NotificationDelivery, Run, RunEvent
from cloud_nte.orchestration.preferences import clean_diagnostics, read_preferences
from tests.test_sharing import share


def test_upgrade_preserves_existing_preferences_runs_and_pending_deliveries(settings):
    settings.prepare()
    engine, sessions = make_database(settings.database_url)
    with sessions.begin() as db:
        account = Account(name="旧账号")
        db.add(account)
        db.flush()
        run = Run(
            account_id=account.id,
            task_id="cloud_balance",
            status="succeeded",
            result={"message": "已读取"},
        )
        db.add(run)
        db.flush()
        run_id = run.id
        db.add(AppPreference(key="diagnostics", value={"retention_days": 7}))
        db.add(
            NotificationDelivery(run_id=run_id, channel="webhook", status="pending", revision="old")
        )
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(Path(models.__file__).resolve().parents[1] / "migrations")
    )
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0013")
    engine.dispose()
    upgraded, sessions = make_database(settings.database_url)
    try:
        with sessions() as db:
            assert read_preferences(db).retention_days == 7 and read_preferences(db).save_logs
            assert db.get(Run, run_id).result == {"message": "已读取"}
            delivery = db.get(NotificationDelivery, (run_id, "webhook"))
            assert delivery.status == "pending" and delivery.payload is None
    finally:
        upgraded.dispose()


def test_downloads_are_scoped_and_support_webm_ranges_and_full_log_export(
    client, account, settings
):
    ctrl = client.app.state.controller
    assert client.put("/api/v1/settings/diagnostics", json={"save_recordings": True}).is_success
    with ctrl.sessions.begin() as db:
        run = ctrl.enqueue(db, account["id"], "account_status", {})
        run_id = run.id
        for index in range(510):
            ctrl.event(db, run.id, f"诊断样本 {index}")
        ctrl.finish(db, run, {"status": "succeeded", "message": "已结束"})
    path = settings.data_dir / "artifacts" / (run_id + ".webm")
    path.write_bytes(b"range-test-webm")
    _, prefix = share(client, account["id"])
    for origin in ["/api/v1", prefix]:
        base = f"{origin}/runs/{run_id}/files"
        meta = client.get(base).json()
        assert (
            meta["recording"],
            meta["logs"],
            meta["recording_bytes"],
            meta["retention_days"],
        ) == ("available", "available", 15, 3)
        response = client.get(base + "/recording")
        assert (
            response.content == path.read_bytes()
            and response.headers["content-type"] == "video/webm"
        )
        assert (
            "attachment" in response.headers["content-disposition"]
            and run_id in response.headers["content-disposition"]
        )
        part = client.get(base + "/recording", headers={"Range": "bytes=1-4"})
        assert (
            part.status_code == 206
            and part.content == b"ange"
            and part.headers["content-range"] == "bytes 1-4/15"
        )
        logs = client.get(base + "/logs")
        rows = [json.loads(line) for line in logs.content.decode().splitlines()]
        assert len(rows) == 512 and rows[-2]["message"] == "诊断样本 509"
        assert {row["run_id"] for row in rows} == {run_id} and ".jsonl" in logs.headers[
            "content-disposition"
        ]
    other = client.post("/api/v1/accounts", json={"name": "旁观账号"}).json()
    _, other_prefix = share(client, other["id"])
    for suffix in ("", "/recording", "/logs"):
        assert client.get(f"{other_prefix}/runs/{run_id}/files{suffix}").status_code == 404
    client.cookies.clear()
    assert client.get(f"/api/v1/runs/{run_id}/files/recording").status_code == 401


def test_disabled_logs_keep_receipts_and_active_or_expired_files_are_not_exported(
    client, account, settings
):
    ctrl = client.app.state.controller
    root = settings.data_dir / "artifacts"
    assert client.put(
        "/api/v1/settings/diagnostics", json={"save_logs": False, "save_recordings": True}
    ).is_success
    with ctrl.sessions.begin() as db:
        run = ctrl.enqueue(db, account["id"], "account_status", {})
        run_id = run.id
        run.status, run.started_at = "running", time.time() - 4 * 86400
        channel = queue.Queue()
        channel.put({"type": "log", "message": "不保存这行普通日志"})
        channel.put(
            {
                "type": "step_result",
                "message": "业务回执",
                "details": {"step": "coffee", "status": "succeeded"},
            }
        )
        ctrl.drain_events(db, run, {"events": channel})
    base = f"/api/v1/runs/{run_id}/files"
    part = root / (run_id + ".webm.part")
    part.write_bytes(b"unfinished")
    old = time.time() - 4 * 86400
    os.utime(part, (old, old))
    clean_diagnostics(ctrl.sessions, root, time.time(), 7)
    with ctrl.sessions() as db:
        messages = list(db.scalars(select(RunEvent.message).where(RunEvent.run_id == run_id)))
        assert "业务回执" in messages and "不保存这行普通日志" not in messages
    assert part.exists() and client.get(base).json()["recording"] == "pending"
    assert (
        client.get(base + "/recording").status_code == 404
        and client.get(base + "/logs").status_code == 404
    )
    assert client.get(base).json()["logs"] == "disabled"
    path = root / (run_id + ".webm")
    part.rename(path)
    with ctrl.sessions.begin() as db:
        run = db.get(Run, run_id)
        ctrl.finish(db, run, {"status": "failed"})
        run.finished_at = old
    assert client.get(base + "/recording").status_code == 410
    clean_diagnostics(ctrl.sessions, root, time.time(), 7)
    with ctrl.sessions() as db:
        assert "业务回执" in db.scalars(select(RunEvent.message)).all()
    assert not path.exists()


def test_file_deletion_leaves_sqlite_writer_free_for_receipts(client, account, settings, monkeypatch):
    ctrl = client.app.state.controller
    now = time.time()
    with ctrl.sessions.begin() as db:
        old = Run(account_id=account["id"], task_id="routine_plan", status="succeeded",
                  finished_at=now - 5 * 86400)
        db.add(old)
        active = ctrl.enqueue(db, account["id"], "stamina_farm", {})
    path = settings.data_dir / "artifacts" / f"{old.id}.webm"
    path.write_bytes(b"expired")
    unlink = Path.unlink

    def remove_file(file, **kwargs):
        if file == path:
            with ctrl.sessions.begin() as db:
                db.connection().exec_driver_sql("PRAGMA busy_timeout=0")
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                assert db.get(Run, old.id).recording_purged_at == now
                ctrl.event(db, active.id, "领奖待核对", details={"reward_submission": {"pending": True}})
        unlink(file, **kwargs)

    monkeypatch.setattr(Path, "unlink", remove_file)
    clean_diagnostics(ctrl.sessions, path.parent, now, 7)
    assert not path.exists()
    with ctrl.sessions() as db:
        assert "领奖待核对" in db.scalars(select(RunEvent.message)).all()


def test_raising_retention_cannot_resurrect_purged_diagnostic_logs(client, account, settings):
    ctrl = client.app.state.controller
    now = time.time()
    with ctrl.sessions.begin() as db:
        run = ctrl.enqueue(db, account["id"], "account_status", {})
        run_id = run.id
        ctrl.event(db, run_id, "保留业务回执", details={"step": "coffee", "status": "succeeded"})
        ctrl.finish(db, run, {"status": "succeeded"})
        run.finished_at = now - 4 * 86400
    clean_diagnostics(ctrl.sessions, settings.data_dir / "artifacts", now, 7)
    assert client.put("/api/v1/settings/diagnostics", json={"retention_days": 30}).is_success
    base = f"/api/v1/runs/{run_id}/files"
    assert (
        client.get(base).json()["logs"] == "expired"
        and client.get(base + "/logs").status_code == 410
    )
    with ctrl.sessions() as db:
        assert db.get(Run, run_id).diagnostics_purged_at == now
        assert (
            db.scalar(select(RunEvent.message).where(RunEvent.run_id == run_id)) == "保留业务回执"
        )
