import time

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.web.cloud_queue import QUEUE_EVENT, QueueTracker


def test_queue_telemetry_rate_and_final_wait():
    events, now = [], [10]
    tracker = QueueTracker(events.append, clock=lambda: now[0])
    sample = {"node": "fixture", "position": 30, "total": 80, "estimate_minutes": 5}
    tracker.update(sample)
    now[0] = 12
    tracker.update({**sample, "position": 29})
    assert len(events) == 1
    now[0] = 16
    tracker.update({**sample, "position": 28})
    now[0] = 30
    tracker.finish("entered")
    assert [e["details"]["phase"] for e in events] == ["waiting", "waiting", "entered"]
    assert events[-1]["details"]["wait_seconds"] == 20


def test_queue_stats_latest_per_run_and_crashed_worker(client, account, app):
    with app.state.sessions.begin() as db:
        for i, (status, phase, seconds) in enumerate(
            [
                ("succeeded", "entered", 120),
                ("failed", "waiting", 20),
                ("running", "waiting", 45),
                ("failed", "timeout", 300),
            ]
        ):
            run = Run(account_id=account["id"], task_id="browser_probe", status=status)
            db.add(run)
            db.flush()
            for elapsed in (1, seconds):
                db.add(
                    RunEvent(
                        run_id=run.id,
                        message=QUEUE_EVENT,
                        details={
                            "node": "fixture",
                            "position": 2,
                            "total": 30,
                            "estimate_minutes": 5,
                            "wait_seconds": elapsed,
                            "phase": phase,
                        },
                    )
                )
            if i == 3:
                run.result = {"code": "queue_timeout"}
        old = Run(account_id=account["id"], task_id="browser_probe", status="succeeded")
        db.add(old)
        db.flush()
        db.add(
            RunEvent(
                run_id=old.id,
                message=QUEUE_EVENT,
                created_at=time.time() - 8 * 86400,
                details={"phase": "entered"},
            )
        )
    stats = client.get("/api/v1/queue/stats").json()
    assert stats["attempts"] == 4
    assert stats["entered"] == 1 and stats["average_wait_seconds"] == 120
    assert stats["timeouts"] == 1
    assert stats["current"]["wait_seconds"] == 45
    assert sorted(i["phase"] for i in stats["history"]) == [
        "entered",
        "failed",
        "timeout",
        "waiting",
    ]
