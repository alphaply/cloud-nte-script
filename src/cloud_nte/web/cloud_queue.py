"""Cloud-provider queue telemetry; SQLite writes remain in the controller."""

import time

QUEUE_EVENT = "官方排队状态"


class QueueTracker:
    def __init__(self, emit, clock=time.monotonic):
        self.emit, self.clock = emit, clock
        self.started = None
        self.last_emit = -float("inf")
        self.latest = {}

    def update(self, snapshot):
        now = self.clock()
        if self.started is None:
            self.started = now
        self.latest = {**snapshot, "wait_seconds": round(now - self.started, 1)}
        if now - self.last_emit >= 5:
            self._emit("waiting")
            self.last_emit = now

    def finish(self, phase):
        if self.started is not None:
            self.latest["wait_seconds"] = round(self.clock() - self.started, 1)
            self._emit(phase)

    def _emit(self, phase):
        if self.emit:
            self.emit({"type": "cloud_queue", "details": {**self.latest, "phase": phase}})


def queue_statistics(db, retention_days):
    from sqlalchemy import func, select

    from cloud_nte.core.models import Account, Run, RunEvent

    cutoff = time.time() - retention_days * 86400
    latest = (
        select(func.max(RunEvent.id).label("id"))
        .where(RunEvent.message == QUEUE_EVENT, RunEvent.created_at >= cutoff)
        .group_by(RunEvent.run_id)
        .subquery()
    )
    rows = db.execute(
        select(RunEvent, Run, Account.name)
        .join(latest, latest.c.id == RunEvent.id)
        .join(Run, Run.id == RunEvent.run_id)
        .join(Account, Account.id == Run.account_id)
        .order_by(RunEvent.id.desc())
        .limit(200)
    )
    items = []
    for event, run, account_name in rows:
        details = dict(event.details)
        phase = details.get("phase", "waiting")
        # A crashed or timed-out worker may never publish its final queue event.
        if phase != "entered" and run.status not in ("running", "queued"):
            code = (run.result or {}).get("code")
            phase = "timeout" if code in ("queue_timeout", "timeout", "time_budget") else run.status
        items.append(
            {
                **details,
                "phase": phase,
                "run_id": run.id,
                "account_name": account_name,
                "created_at": run.created_at,
                "updated_at": event.created_at,
                "run_status": run.status,
            }
        )
    entered = [item["wait_seconds"] for item in items if item["phase"] == "entered"]
    return {
        "retention_days": retention_days,
        "sample_limit": 200,
        "attempts": len(items),
        "entered": len(entered),
        "timeouts": sum(i["phase"] == "timeout" for i in items),
        "average_wait_seconds": round(sum(entered) / len(entered), 1) if entered else None,
        "current": next(
            (i for i in items if i["run_status"] == "running" and i["phase"] == "waiting"), None
        ),
        "history": items,
    }
