"""Remove one local game account and the files owned by its runs."""

import os
import re
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path

from fastapi import HTTPException
from filelock import FileLock, Timeout
from sqlalchemy import delete, select
from sqlalchemy.exc import DatabaseError
from starlette.concurrency import run_in_threadpool

from cloud_nte.core.models import (
    Account,
    AccountAutomation,
    AccountShare,
    BagelDay,
    CloudReceipt,
    OverworldPeriod,
    RoutinePlan,
    Run,
    RunEvent,
    Schedule,
)
from cloud_nte.core.schemas import StrictModel
from cloud_nte.orchestration.preferences import ACTIVE, ARTIFACT_NAME
from cloud_nte.orchestration.storage_files import directory, regular


class AccountDeletion(StrictModel):
    ok: bool = True
    warning: str | None = None


def _owned_paths(data, account, run_uids):
    profiles, artifacts, logs = data / "profiles", data / "artifacts", data / "auction-history"
    for root in (profiles, artifacts, logs):
        if os.path.lexists(root) and not directory(root):
            raise HTTPException(409, "账号数据目录异常，请检查目录后再删除")
    profile = profiles / account.id
    lock = profile.with_suffix(".lock")
    if os.path.lexists(lock):
        info = lock.lstat()
        if not regular(info) or info.st_nlink != 1:
            raise HTTPException(409, "账号浏览器锁文件异常，请检查后再删除")
        # A browser orphaned by a controller restart may still own this profile.
        try:
            with FileLock(lock, timeout=0):
                pass
        except Timeout as exc:
            raise HTTPException(409, "该账号的浏览器仍在使用中，请先关闭后再删除") from exc
        if lock.exists():
            yield lock
    if os.path.lexists(profile):
        yield profile
    if run_uids and artifacts.exists():
        for path in artifacts.iterdir():
            if path.name[:32] not in run_uids:
                continue
            suffix = path.name[32:]
            if re.fullmatch(r"_(?:weekly_)?approach(?:_\d+)?", suffix):
                yield path
            elif (ARTIFACT_NAME.fullmatch(path.name)
                  or re.fullmatch(r"_counter_unreadable_(?:first|last)\.json", suffix)) and regular(path.lstat()):
                yield path
    if run_uids and logs.exists():
        from cloud_nte.game.modules.auction.evidence import auction_log_code

        codes = {auction_log_code(uid, run_id) for run_id, uid in run_uids.items() if uid}
        for path in logs.iterdir():
            if (path.name[:24] in codes and re.fullmatch(r"(?:-\d{4})?\.jsonl", path.name[24:])
                    and regular(path.lstat())):
                yield path


def _delete_auction_history(db, path, account, run_uids, cleanup):
    if not path.exists():
        return
    info = path.lstat()
    if not regular(info) or info.st_nlink != 1:
        raise HTTPException(409, "竞拍记录文件异常，请检查后再删除")
    connection = db.connection()
    connection.exec_driver_sql("ATTACH DATABASE ? AS auction", (str(path),))
    cleanup.callback(connection.exec_driver_sql, "DETACH DATABASE auction")
    tables = set(connection.exec_driver_sql(
        "SELECT name FROM auction.sqlite_master WHERE type='table'"
    ).scalars())
    # A local account may have changed game UID. Match both generations of
    # the ledger by run and retain a shared UID until its last owner is gone.
    owned = {account.expected_uid} if account.expected_uid else set()
    shared = set(db.scalars(select(Account.expected_uid).where(Account.id != account.id)))
    for table in ("matches", "sea_runs"):
        if table in tables:
            for run_id, uid, owner in connection.exec_driver_sql(
                f"SELECT a.run_id, a.account, r.account_id FROM auction.{table} a "
                "JOIN main.runs r ON r.id = a.run_id"
            ):
                if owner == account.id:
                    run_uids[run_id] = uid
                    owned.add(uid)
                else:
                    shared.add(uid)
    exclusive = [(uid,) for uid in owned - shared]
    if not exclusive:
        return
    for table in (
        "matches", "sea_turns", "sea_games", "sea_runs", "auction_actions",
        "auction_pending", "auction_warehouse_sales", "auction_storage_ack",
    ):
        if table in tables:
            connection.exec_driver_sql(f"DELETE FROM auction.{table} WHERE account = ?", exclusive)


def _remove_account(controller, account_id):
    data = controller.settings.data_dir
    sessions = controller.sessions
    # Keep the connection until after the transaction so SQLite can detach the ledger.
    with sessions.kw["bind"].connect() as connection, ExitStack() as cleanup, ExitStack() as undo:
        with sessions(bind=connection) as db, db.begin():
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            account = db.get(Account, account_id)
            if not account or not re.fullmatch(r"[0-9a-f]{32}", account.id):
                raise HTTPException(404, "账号不存在")
            runs = select(Run.id).where(Run.account_id == account.id)
            if db.scalar(runs.where(Run.status.in_(ACTIVE))) or any(
                w.get("account_id") == account.id for w in controller.workers.values()
            ):
                raise HTTPException(409, "请先停止或取消该账号的任务后再删除")
            if controller.inspection.owns(account):
                raise HTTPException(409, "请先结束该账号的诊断后再删除")

            run_uids = dict.fromkeys(db.scalars(runs), account.expected_uid)
            _delete_auction_history(db, data / "auction.sqlite3", account, run_uids, cleanup)
            # Move the profile as a unit. Never traverse links or accept filenames
            # from run results. A locked file or a failed commit restores every move.
            trash = Path(tempfile.mkdtemp(prefix=".account-delete-", dir=data))
            undo.callback(trash.rmdir)
            for index, path in enumerate(_owned_paths(data, account, run_uids)):
                staged = path.rename(trash / str(index))
                undo.callback(staged.rename, path)

            db.execute(delete(RunEvent).where(RunEvent.run_id.in_(runs)))
            # Deliveries and redemption states cascade from runs and accounts.
            # Taygedo has its own identities and credentials, with no game-account FK.
            for model in (
                Run, Schedule, RoutinePlan, AccountShare, AccountAutomation,
                CloudReceipt, BagelDay, OverworldPeriod,
            ):
                db.execute(delete(model).where(model.account_id == account.id))
            db.delete(account)
        undo.pop_all()
    return trash


async def remove_account(controller, account_id):
    # Serialize with new scheduler claims, hosted diagnostics and retention cleanup.
    async with controller.tick_lock, controller.maintenance_lock:
        try:
            trash = await run_in_threadpool(_remove_account, controller, account_id)
        except (OSError, DatabaseError) as exc:
            raise HTTPException(409, "无法清理账号数据，请检查文件占用和目录权限后重试") from exc
        if (controller.inspection.failure or {}).get("account_id") == account_id:
            controller.inspection.failure = None
    # Large browser caches must not hold the SQLite writer or block other accounts.
    try:
        await run_in_threadpool(shutil.rmtree, trash)
    except OSError:
        return AccountDeletion(warning=f"账号已删除。部分文件仍被占用，请清理数据目录下的 {trash.name}。")
    return AccountDeletion()
