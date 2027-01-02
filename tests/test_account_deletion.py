import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from filelock import FileLock
from sqlalchemy import select, text

from cloud_nte.core.models import (
    Account,
    AccountAutomation,
    AccountRedeemCodeState,
    AccountShare,
    AppPreference,
    BagelDay,
    CloudReceipt,
    NotificationDelivery,
    OverworldPeriod,
    RemoteRedeemCode,
    RoutinePlan,
    Run,
    RunEvent,
    Schedule,
    TaygedoAccount,
)
from cloud_nte.game.modules.auction.evidence import auction_log_code
from cloud_nte.orchestration.inspection import Reservation
from tests.test_sharing import share


def seed(app, account):
    key, uid = account["id"], account["expected_uid"]
    with app.state.sessions.begin() as db:
        run = Run(account_id=key, task_id="daily_routine", status="succeeded")
        db.add(run)
        db.flush()
        db.add_all([
            RunEvent(run_id=run.id, message="账号统计", details={"account_uid": uid}),
            NotificationDelivery(run_id=run.id, channel="email", revision="one", status="pending"),
            Schedule(account_id=key, task_id="daily_routine", cron="0 8 * * *",
                     next_run_at=time.time() - 60, enabled=True),
            AccountAutomation(account_id=key),
            CloudReceipt(account_id=key, receipt_id="gift", state="confirmed"),
            BagelDay(account_id=key, game_uid=uid, game_date="2026-12-01"),
            OverworldPeriod(account_id=key, game_uid=uid, period="day:2026-12-01"),
            AccountRedeemCodeState(account_id=key, region="国服", code="MIRTH", status="redeemed"),
        ])
    data = app.state.settings.data_dir
    profile = data / "profiles" / key / "Default"
    profile.mkdir(parents=True)
    (profile / "Cookies").write_bytes(b"local")
    for suffix in (".png", "_redeem_failed.png", ".webm", ".webm.part",
                   ".inputs.jsonl", ".official.jsonl", "_counter_unreadable_first.json"):
        (data / "artifacts" / (run.id + suffix)).write_bytes(b"evidence")
    folder = data / "artifacts" / (run.id + "_approach_2")
    folder.mkdir()
    (folder / "0001.png").write_bytes(b"diagnostic")
    logs = data / "auction-history"
    logs.mkdir(exist_ok=True)
    (logs / f"{auction_log_code(uid, run.id)}-0001.jsonl").write_text("{}", encoding="utf-8")
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger, ledger:
        ledger.execute("CREATE TABLE IF NOT EXISTS sea_runs (account TEXT, run_id TEXT)")
        ledger.execute("INSERT INTO sea_runs VALUES (?, ?)", (uid, run.id))
    return run.id


def test_delete_only_owned_records_files_and_schedules(client, app, settings, account):
    other = client.post("/api/v1/accounts", json={"name": "保留", "expected_uid": "20002"}).json()
    first_run, other_run = seed(app, account), seed(app, other)
    key, kept = account["id"], other["id"]
    data = settings.data_dir
    profiles, artifacts = data / "profiles", data / "artifacts"
    (artifacts / "manual.txt").write_bytes(b"manual")
    (artifacts / (first_run + "extra.png")).write_bytes(b"unrelated")
    _, prefix = share(client, key)
    share(client, kept)
    with app.state.sessions.begin() as db:
        db.add(AppPreference(key="sentinel", value={"keep": True}))
        db.add(RemoteRedeemCode(region="国服", code="MIRTH", event="活动", rewards="奖励",
                                status="checked", verified_at="2026-12-01"))
        # Same name and phone do not bind an independent Taygedo login.
        db.get(Account, key).login_phone = "13800000000"
        db.add(TaygedoAccount(name=account["name"], phone="13800000000", credentials="encrypted",
                              device={}, tasks={}))
    assert client.delete(f"{prefix}/accounts/{key}").status_code == 403
    result = client.delete(f"/api/v1/accounts/{key}")
    assert result.status_code == 200 and result.json() == {"ok": True}
    assert client.delete(f"/api/v1/accounts/{key}").status_code == 404
    assert client.get(prefix + "/accounts").status_code == 401
    assert [a["id"] for a in client.get("/api/v1/accounts").json()] == [kept]
    assert not (profiles / key).exists()
    assert (profiles / kept / "Default/Cookies").read_bytes() == b"local"
    assert {p.name for p in artifacts.iterdir() if not p.name.startswith(other_run)} == {
        "manual.txt", first_run + "extra.png",
    }
    assert (artifacts / (other_run + ".webm")).is_file()
    assert (artifacts / (other_run + "_approach_2/0001.png")).is_file()
    assert not list(data.glob(".account-delete-*"))
    assert [p.name for p in (data / "auction-history").iterdir()] == [
        f"{auction_log_code(other['expected_uid'], other_run)}-0001.jsonl"
    ]
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger:
        assert ledger.execute("SELECT * FROM sea_runs").fetchall() == [("20002", other_run)]
    with app.state.sessions.begin() as db:
        for model in (Schedule, RoutinePlan, AccountShare, AccountAutomation, CloudReceipt,
                      BagelDay, OverworldPeriod, Run, AccountRedeemCodeState):
            assert set(db.scalars(select(model.account_id))) == {kept}, model
        assert list(db.scalars(select(RunEvent.run_id))) == [other_run]
        assert list(db.scalars(select(NotificationDelivery.run_id))) == [other_run]
        assert db.get(AppPreference, "sentinel").value == {"keep": True}
        assert db.get(RemoteRedeemCode, ("国服", "MIRTH"))
        assert db.scalar(select(TaygedoAccount.credentials)) == "encrypted"
        assert not db.execute(text("PRAGMA foreign_key_check")).all()
        assert "auction" not in [row[1] for row in db.execute(text("PRAGMA database_list"))]
        app.state.controller.schedules_due(db, time.time())
        assert list(db.scalars(select(Run.account_id).where(Run.status == "queued"))) == [kept]


@pytest.mark.parametrize("status", ["running", "queued"])
def test_active_account_is_untouched(client, app, account, settings, status):
    key = account["id"]
    profile = settings.data_dir / "profiles" / key
    profile.mkdir()
    with app.state.sessions.begin() as db:
        db.add(Run(account_id=key, task_id="login", status=status))
    result = client.delete(f"/api/v1/accounts/{key}")
    assert result.status_code == 409 and "停止或取消" in result.json()["detail"]
    assert profile.is_dir()
    with app.state.sessions() as db:
        assert db.get(Account, key)
        assert db.scalar(select(Run.status)) == status
        assert db.scalar(select(RoutinePlan.account_id)) == key


def test_inspection_blocks_deletion_and_missing_account_returns_404(client, app, account):
    inspection = app.state.controller.inspection
    inspection.active = Reservation("console", account["id"], account["expected_uid"], 0, None)
    try:
        response = client.delete("/api/v1/accounts/" + account["id"])
        assert response.status_code == 409 and "诊断" in response.json()["detail"]
        assert client.delete("/api/v1/accounts/missing").status_code == 404
    finally:
        inspection.active = None


def test_shared_uid_ledger_survives_until_last_alias_deleted(client, app, settings, account):
    other = client.post("/api/v1/accounts", json={
        "name": "同一角色", "expected_uid": account["expected_uid"],
    }).json()
    run_id = seed(app, account)
    with closing(sqlite3.connect(settings.data_dir / "auction.sqlite3")) as ledger:
        assert client.delete("/api/v1/accounts/" + account["id"]).is_success
        assert ledger.execute("SELECT run_id FROM sea_runs").fetchall() == [(run_id,)]
        assert client.delete("/api/v1/accounts/" + other["id"]).is_success
        assert not ledger.execute("SELECT run_id FROM sea_runs").fetchall()
    assert client.get("/api/v1/accounts").json() == []


def test_rebound_uid_matches_old_runs_and_protects_other_owners(client, app, settings, account):
    other = client.post("/api/v1/accounts", json={"name": "乙", "expected_uid": "20002"}).json()
    seed(app, account)
    kept = seed(app, other)
    # A now points at B's old UID. B's ledger still belongs to B.
    for row, new in ((other, "30003"), (account, "20002")):
        response = client.put("/api/v1/accounts/" + row["id"], json={
            "name": row["name"], "expected_uid": new,
        })
        assert response.is_success
    data = settings.data_dir
    assert client.delete("/api/v1/accounts/" + account["id"]).is_success
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger:
        assert ledger.execute("SELECT * FROM sea_runs").fetchall() == [("20002", kept)]
    assert [p.name for p in (data / "auction-history").iterdir()] == [
        f"{auction_log_code('20002', kept)}-0001.jsonl"
    ]
    assert client.delete("/api/v1/accounts/" + other["id"]).is_success
    assert not list((data / "auction-history").iterdir())
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger:
        assert not ledger.execute("SELECT * FROM sea_runs").fetchall()


def test_locked_file_restores_profile_and_ledger(client, app, settings, account, monkeypatch):
    run_id = seed(app, account)
    original = Path.rename

    def locked(path, target):
        if path.name == run_id + ".webm":
            raise PermissionError("locked")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", locked)
    result = client.delete("/api/v1/accounts/" + account["id"])
    assert result.status_code == 409
    data = settings.data_dir
    assert (data / "profiles" / account["id"] / "Default/Cookies").is_file()
    assert (data / "artifacts" / (run_id + ".png")).is_file()
    assert not list(data.glob(".account-delete-*"))
    assert client.get("/api/v1/accounts").json()[0]["id"] == account["id"]
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger:
        assert ledger.execute("SELECT run_id FROM sea_runs").fetchone() == (run_id,)


def test_database_failure_restores_staged_files_and_run_history(client, app, settings, account):
    run_id = seed(app, account)
    with app.state.sessions.begin() as db:
        db.execute(text("CREATE TRIGGER keep_account BEFORE DELETE ON accounts "
                        "BEGIN SELECT RAISE(ABORT, 'busy'); END"))
    assert client.delete("/api/v1/accounts/" + account["id"]).status_code == 409
    data = settings.data_dir
    assert (data / "profiles" / account["id"] / "Default/Cookies").is_file()
    assert (data / "artifacts" / (run_id + ".png")).is_file()
    assert not list(data.glob(".account-delete-*"))
    with app.state.sessions() as db:
        assert db.get(Account, account["id"]) and db.get(Run, run_id)
        assert db.scalar(select(RunEvent.run_id)) == run_id
    with closing(sqlite3.connect(data / "auction.sqlite3")) as ledger:
        assert ledger.execute("SELECT run_id FROM sea_runs").fetchone() == (run_id,)


def test_never_removes_files_through_a_linked_profile_root(client, settings, account, tmp_path):
    profiles = settings.data_dir / "profiles"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / account["id"]).mkdir(parents=True)
    profiles.rmdir()
    try:
        profiles.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    assert client.delete("/api/v1/accounts/" + account["id"]).status_code == 409
    assert (elsewhere / account["id"]).is_dir()
    assert client.get("/api/v1/accounts").json()[0]["id"] == account["id"]


def test_profile_link_is_removed_without_following_it(client, settings, account, tmp_path):
    target = tmp_path / "other"
    target.mkdir()
    sentinel = target / "Cookies"
    sentinel.write_bytes(b"protected")
    profile = settings.data_dir / "profiles" / account["id"]
    try:
        profile.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    assert client.delete("/api/v1/accounts/" + account["id"]).is_success
    assert not profile.is_symlink() and sentinel.read_bytes() == b"protected"


def test_browser_profile_in_use_blocks_delete_until_released(client, settings, account):
    profile = settings.data_dir / "profiles" / account["id"]
    profile.mkdir()
    lock = profile.with_suffix(".lock")
    url = "/api/v1/accounts/" + account["id"]
    with FileLock(lock, timeout=0):
        response = client.delete(url)
        assert response.status_code == 409 and "浏览器" in response.json()["detail"]
        assert profile.is_dir()
    assert client.delete(url).is_success
    assert not profile.exists() and not lock.exists()


def test_invalid_ledger_does_not_orphan_files_or_account(client, settings, account):
    data = settings.data_dir
    profile = data / "profiles" / account["id"]
    profile.mkdir()
    ledger = data / "auction.sqlite3"
    ledger.write_bytes(b"unreadable")
    assert client.delete("/api/v1/accounts/" + account["id"]).status_code == 409
    assert client.get("/api/v1/accounts").json()[0]["id"] == account["id"]
    assert profile.exists() and ledger.read_bytes() == b"unreadable"


def test_post_commit_cleanup_error_warns_without_exposing_old_profile(client, settings, account, monkeypatch):
    data = settings.data_dir
    profile = data / "profiles" / account["id"]
    profile.mkdir()

    def busy(_):
        raise PermissionError("busy")

    with monkeypatch.context() as patch:
        patch.setattr("cloud_nte.web.account_deletion.shutil.rmtree", busy)
        response = client.delete("/api/v1/accounts/" + account["id"])
    assert response.is_success and response.json()["ok"]
    assert not profile.exists() and client.get("/api/v1/accounts").json() == []
    trash, = data.glob(".account-delete-*")
    assert trash.name in response.json()["warning"]
