"""Storage snapshots and explicit, preview-bound cleanup for the owner."""

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import LargeBinary, cast, delete, func, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.core.schemas import StrictModel
from cloud_nte.orchestration.controller import ACTIVE, TERMINAL
from cloud_nte.orchestration.preferences import (
    disposable_events,
    pending_delivery,
    retained_snapshot,
)
from cloud_nte.orchestration.storage_files import Candidate, inventory

Category = Literal["diagnostics", "history", "downloads"]
CATEGORIES = ("diagnostics", "history", "downloads")
ACTIVE_RUN = select(Run.id).where(Run.status.in_(ACTIVE)).limit(1)
FINISHED = Run.status.in_(TERMINAL) & ~pending_delivery()
HISTORY = FINISHED & Run.result_purged_at.is_(None)
EVENTS = RunEvent.run_id.in_(select(Run.id).where(FINISHED))


class StorageConflict(Exception):
    pass


class Usage(StrictModel):
    size_bytes: int = 0
    reclaimable_bytes: int = 0
    count: int = 0


class StorageReport(StrictModel):
    diagnostics: Usage
    history: Usage
    downloads: Usage
    protected: Usage
    managed: bool
    busy_reason: str | None


class CleanupResult(StrictModel):
    released_bytes: int
    removed_files: int
    skipped_files: int
    history_count: int
    compacted: bool | None


@dataclass
class Snapshot:
    report: StorageReport
    fingerprint: bytes
    files: list[Candidate]


def field_size(column):
    return func.coalesce(func.length(cast(column, LargeBinary)), 0)


def history_usage(db, fingerprint):
    """Estimate variable-length payloads, not the still-required run metadata or receipts."""
    runs = (
        select(
            Run.id,
            field_size(Run.params) + field_size(Run.result) + field_size(Run.config_snapshot),
            field_size(retained_snapshot()) + 6,  # {} and null
        )
        .where(HISTORY)
        .order_by(Run.id)
    )
    events = disposable_events(
        select(
            RunEvent.id,
            field_size(RunEvent.message) + field_size(RunEvent.details),
        ).where(EVENTS)
    ).order_by(RunEvent.id)
    size = db.scalar(text("PRAGMA freelist_count")) * db.scalar(text("PRAGMA page_size"))
    count = 0
    for run_id, before, after in db.execute(runs):
        fingerprint.update(f"run:{run_id}:{before}:{after}\n".encode())
        size += max(0, before - after)
        count += 1
    for event_id, length in db.execute(events):
        fingerprint.update(f"event:{event_id}:{length}\n".encode())
        size += length
    return Usage(size_bytes=size, reclaimable_bytes=size, count=count)


def database_size(data):
    total = 0
    for suffix in ("", "-wal"):
        try:
            total += (data / f"cloud-nte.db{suffix}").stat().st_size
        except FileNotFoundError:
            continue
    return total


def snapshot(db, data, work, categories=CATEGORIES, busy_reason=None):
    files, protected = inventory(data, work, categories)
    fingerprint = hashlib.sha256()
    report = StorageReport(
        diagnostics=Usage(),
        history=Usage(),
        downloads=Usage(),
        protected=Usage(),
        busy_reason=busy_reason,
        managed=work is not None,
    )
    for entry in sorted(files, key=lambda item: str(item.path)):
        fingerprint.update(repr(entry).encode())
        usage = getattr(report, entry.category)
        usage.count += 1
        usage.size_bytes += entry.size
        usage.reclaimable_bytes += entry.reclaimable
    if "history" in categories:
        report.history = history_usage(db, fingerprint)
        report.history.size_bytes = min(report.history.size_bytes, database_size(data))
        report.history.reclaimable_bytes = report.history.size_bytes
    report.protected.size_bytes = max(0, protected - report.history.size_bytes)
    return Snapshot(report, fingerprint.digest(), files)


def purge_history(db):
    now = time.time()
    db.execute(disposable_events(delete(RunEvent).where(EVENTS)))
    # Keep run identity, dedupe keys, observations and delivery state for future scheduling.
    db.execute(
        update(Run)
        .where(HISTORY)
        .values(
            params={},
            result=None,
            config_snapshot=retained_snapshot(),
            result_purged_at=now,
            diagnostics_purged_at=now,
        )
    )


def compact(engine):
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM")
            return conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").one()[0] == 0
    except SQLAlchemyError:
        # An open reader or low disk space can prevent compaction after a successful purge.
        return False


def cleanup(sessions, data: Path, work, categories, expected):
    before = database_size(data)
    with sessions.begin() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        if db.scalar(ACTIVE_RUN):
            raise StorageConflict("当前有运行或排队中的任务，请空闲后重试。")
        current = snapshot(db, data, work, categories)
        if current.fingerprint != expected:
            raise StorageConflict("待清理内容已变化，请重新预览。")
        if "history" in categories:
            purge_history(db)
    removed = released = 0
    for item in current.files:
        try:
            if item.remove():
                removed += 1
                released += item.reclaimable
        except OSError:
            continue  # Windows may temporarily keep a download locked.
    compacted = None
    if "history" in categories:
        compacted = compact(sessions.kw["bind"])
        released += max(0, before - database_size(data))
    return CleanupResult(
        released_bytes=released,
        removed_files=removed,
        skipped_files=len(current.files) - removed,
        history_count=current.report.history.count,
        compacted=compacted,
    )
