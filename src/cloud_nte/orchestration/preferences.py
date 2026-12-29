"""Optional diagnostics never control accounting or game-state observations."""

import re
from itertools import islice

from pydantic import Field
from sqlalchemy import delete, func, or_, select, update

from cloud_nte.core.models import AppPreference, NotificationDelivery, Run, RunEvent
from cloud_nte.core.schemas import StrictModel
from cloud_nte.web.cloud_queue import QUEUE_EVENT

DAY = 86400
ACTIVE = ("queued", "running")
ENDED_AT = func.coalesce(Run.finished_at, Run.created_at)
ARTIFACT_NAME = re.compile(
    r"([0-9a-f]{32})(?:_[a-z0-9_]{1,60}\.png|\.png|\.webm(?:\.part)?|\.(?:inputs|official)\.jsonl)"
)


class DiagnosticPreferences(StrictModel):
    save_logs: bool = True
    save_recordings: bool = False
    verbose_logs: bool = False
    screenshots: bool = False
    performance_history: bool = True
    retention_days: int = Field(default=3, ge=1, le=90)
    recording_retention_days: int = Field(default=3, ge=1, le=90)
    result_retention_days: int = Field(default=30, ge=1, le=365)


def read_preferences(db):
    row = db.get(AppPreference, "diagnostics")
    return DiagnosticPreferences.model_validate(row.value if row else {})


def result_expiration(run, preferences, now):
    if run.status in ACTIVE:
        return None, False
    ended = run.finished_at if run.finished_at is not None else run.created_at
    expires = ended + preferences.result_retention_days * DAY
    return expires, run.result_purged_at is not None or expires <= now


def disposable_events(statement):
    """Never remove accounting, reward deduplication or last observed game state."""
    for key in (
        "step",
        "account_observation",
        "cultivation_snapshot",
        "reward_submission",
        "owner_reward_submission",
        "combat_summary",
    ):
        statement = statement.where(RunEvent.details[key].as_string().is_(None))
    return statement.where(RunEvent.message != QUEUE_EVENT)


def retained_snapshot():
    return func.json_object(
        "diagnostics", func.json_extract(Run.config_snapshot, "$.diagnostics"),
        "plan", func.json_object("name", func.json_extract(Run.config_snapshot, "$.plan.name")),
    )


def pending_delivery():
    return select(NotificationDelivery.run_id).where(
        NotificationDelivery.run_id == Run.id, NotificationDelivery.status.in_(("pending", "sending"))
    ).exists()


def clean_diagnostics(sessions, directory, now, queue_days):
    # Slow directory scans and deletes on NAS must never hold the SQLite writer.
    with sessions.begin() as db:
        preferences = read_preferences(db)
        cutoff = now - preferences.retention_days * DAY
        recording_cutoff = now - preferences.recording_retention_days * DAY
        _purge_history(db, now, queue_days, cutoff, recording_cutoff,
                       now - preferences.result_retention_days * DAY)
    _purge_files(sessions, directory, cutoff, recording_cutoff)
    return preferences


def _purge_history(db, now, queue_days, cutoff, recording_cutoff, result_cutoff):
    finished = select(Run.id).where(Run.status.not_in(ACTIVE))
    expired = finished.where(ENDED_AT <= cutoff)
    legacy = finished.where(Run.finished_at.is_(None))
    diagnostics = delete(RunEvent).where(
        or_(RunEvent.run_id.in_(expired), RunEvent.run_id.in_(legacy) & (RunEvent.created_at <= cutoff)),
    )
    db.execute(disposable_events(diagnostics))
    db.execute(
        update(Run)
        .where(
            Run.diagnostics_purged_at.is_(None),
            Run.id.in_(expired),
        )
        .values(diagnostics_purged_at=now)
    )
    db.execute(
        delete(RunEvent).where(
            RunEvent.run_id.in_(finished),
            RunEvent.message == QUEUE_EVENT,
            RunEvent.created_at < now - queue_days * DAY,
        )
    )
    db.execute(
        update(Run)
        .where(Run.recording_purged_at.is_(None),
               Run.id.in_(finished.where(ENDED_AT <= recording_cutoff)))
        .values(recording_purged_at=now)
    )
    db.execute(
        update(Run)
        .where(Run.result_purged_at.is_(None), ~pending_delivery(),
               Run.id.in_(finished.where(ENDED_AT <= result_cutoff)))
        .values(result=None, params={}, result_purged_at=now, config_snapshot=retained_snapshot())
    )


def _purge_files(sessions, directory, cutoff, recording_cutoff):
    paths = iter(directory.iterdir())
    while batch := list(islice(paths, 400)):
        files = {}
        for path in batch:
            match = ARTIFACT_NAME.fullmatch(path.name)
            if match and not path.is_symlink() and path.is_file():
                files.setdefault(match[1], []).append(path)
        if not files:
            continue
        with sessions() as db:
            rows = {
                row.id: row
                for row in db.execute(
                    select(Run.id, Run.status, ENDED_AT.label("ended_at"), Run.diagnostics_purged_at,
                           Run.recording_purged_at).where(Run.id.in_(files))
                )
            }
        for run_id, recordings in files.items():
            run = rows.get(run_id)
            if run and run.status in ACTIVE:
                continue
            for path in recordings:
                try:
                    ended_at = run.ended_at if run else path.stat().st_mtime
                    recording = path.suffix != ".png"
                    deadline = recording_cutoff if recording else cutoff
                    purged = run and (run.recording_purged_at if recording else run.diagnostics_purged_at)
                    if ended_at <= deadline or purged is not None:
                        path.unlink(missing_ok=True)
                except OSError:
                    continue  # A download can still hold the file open on Windows; retry next pass.
