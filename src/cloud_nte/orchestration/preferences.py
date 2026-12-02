"""Optional diagnostics never control accounting or game-state observations."""

import re

from pydantic import Field
from sqlalchemy import delete, or_, select, update

from cloud_nte.core.models import AppPreference, Run, RunEvent
from cloud_nte.core.schemas import StrictModel
from cloud_nte.web.cloud_queue import QUEUE_EVENT


class DiagnosticPreferences(StrictModel):
    save_logs: bool = True
    save_recordings: bool = False
    verbose_logs: bool = False
    screenshots: bool = False
    performance_history: bool = True
    retention_days: int = Field(default=3, ge=1, le=90)


def read_preferences(db):
    row = db.get(AppPreference, "diagnostics")
    return DiagnosticPreferences.model_validate(row.value if row else {})


def clean_diagnostics(db, directory, now, queue_days):
    cutoff = now - read_preferences(db).retention_days * 86400
    finished = select(Run.id).where(Run.status.not_in(("queued", "running")))
    expired = finished.where(Run.finished_at < cutoff)
    legacy = finished.where(Run.finished_at.is_(None))
    diagnostics = delete(RunEvent).where(
        or_(
            RunEvent.run_id.in_(expired),
            RunEvent.run_id.in_(legacy) & (RunEvent.created_at < cutoff),
        ),
        RunEvent.message != QUEUE_EVENT,
    )
    for key in (
        "step",
        "account_observation",
        "cultivation_snapshot",
        "reward_submission",
        "combat_summary",
    ):
        diagnostics = diagnostics.where(RunEvent.details[key].as_string().is_(None))
    db.execute(diagnostics)
    db.execute(
        update(Run)
        .where(
            Run.diagnostics_purged_at.is_(None),
            or_(Run.id.in_(expired), Run.id.in_(legacy) & (Run.created_at < cutoff)),
        )
        .values(diagnostics_purged_at=now)
    )
    db.execute(
        delete(RunEvent).where(
            RunEvent.run_id.in_(finished),
            RunEvent.message == QUEUE_EVENT,
            RunEvent.created_at < now - queue_days * 86400,
        )
    )

    files = {}
    for path in directory.iterdir():
        match = re.fullmatch(
            r"([0-9a-f]{32})(?:_[a-z0-9_]{1,60}\.png|\.png|\.webm(?:\.part)?)", path.name
        )
        if match and not path.is_symlink() and path.is_file():
            files.setdefault(match[1], []).append(path)
    ids = list(files)
    for index in range(0, len(ids), 400):
        group = ids[index : index + 400]
        rows = {
            row.id: row
            for row in db.execute(
                select(Run.id, Run.status, Run.finished_at, Run.diagnostics_purged_at).where(
                    Run.id.in_(group)
                )
            )
        }
        for run_id in group:
            run = rows.get(run_id)
            if run and run.status in ("queued", "running"):
                continue
            for path in files[run_id]:
                try:
                    ended_at = (
                        run.finished_at
                        if run and run.finished_at is not None
                        else path.stat().st_mtime
                    )
                    if ended_at < cutoff or (
                        run and (run.diagnostics_purged_at is not None or path.suffix == ".part")
                    ):
                        path.unlink(missing_ok=True)
                except OSError:
                    continue  # A download can still hold the file open on Windows; retry next pass.
