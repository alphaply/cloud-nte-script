import asyncio
import queue
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, Run, RunEvent, Schedule
from cloud_nte.orchestration.controller import Controller, next_occurrence
from tests.fake_worker import fake_worker


@pytest.fixture
def controller(settings):
    settings.prepare()
    engine, sessions = make_database(settings.database_url)
    ctrl = Controller(settings, sessions, target=fake_worker)
    yield ctrl
    engine.dispose()


async def drain(ctrl, count, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        await ctrl.tick()
        with ctrl.sessions() as db:
            completed = list(
                db.scalars(select(Run).where(Run.status.not_in(("queued", "running"))))
            )
            if len(completed) == count and not ctrl.active:
                return completed
        await asyncio.sleep(0.15)
    await ctrl.stop()
    raise AssertionError("worker did not finish")


@pytest.mark.parametrize(
    "first_uid,expected", [("101", "succeeded"), ("401", "waiting_login"), ("500", "failed")]
)
async def test_serial_workers_advance_after_success_login_expiry_or_crash(
    controller, first_uid, expected
):
    with controller.sessions.begin() as db:
        a = Account(name="first", expected_uid=first_uid)
        b = Account(name="second", expected_uid="102")
        db.add_all([a, b])
        db.flush()
        first = controller.enqueue(db, a.id, "cloud_time", {})
        second = controller.enqueue(db, b.id, "cloud_time", {})
        first_id, second_id = first.id, second.id
    completed = {run.id: run for run in await drain(controller, 2)}
    assert completed[first_id].status == expected
    if first_uid == "500":
        assert "退出码 3" in completed[first_id].result["message"]
    assert completed[second_id].status == "succeeded"
    assert completed[second_id].started_at >= completed[first_id].finished_at


async def test_account_in_use_isolates_account_but_keeps_other_account_queue_running(controller):
    with controller.sessions.begin() as db:
        first = Account(name="occupied", expected_uid="101", auth_status="ready")
        other = Account(name="available", expected_uid="102", auth_status="ready")
        db.add_all([first, other])
        db.flush()
        failed = controller.enqueue(db, first.id, "cloud_time", {})
        controller.finish(
            db,
            failed,
            {
                "status": "waiting_login",
                "code": "account_in_use",
                "message": "other device active",
            },
        )
        held = controller.enqueue(db, first.id, "cloud_time", {})
        following = controller.enqueue(db, other.id, "cloud_time", {})
        failed_id, held_id, following_id, account_id = failed.id, held.id, following.id, first.id
    completed = {run.id: run for run in await drain(controller, 3)}
    assert completed[failed_id].result["code"] == "account_in_use"
    assert completed[held_id].status == "waiting_login"
    assert completed[held_id].started_at is None
    assert completed[following_id].status == "succeeded"
    with controller.sessions() as db:
        assert db.get(Account, account_id).auth_status == "required"
        assert not any(
            event.message == "fixture worker entered"
            for event in db.scalars(select(RunEvent).where(RunEvent.run_id == held_id))
        )


async def test_running_cancel_releases_execution_slot(controller):
    with controller.sessions.begin() as db:
        account = Account(name="cancel", expected_uid="103")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        run_id = run.id
    await controller.tick()
    with controller.sessions.begin() as db:
        controller.cancel(db, db.get(Run, run_id))
    completed = await drain(controller, 1)
    assert completed[0].status == "cancelled"
    assert controller.active is None


async def test_crashed_worker_retains_emitted_reward_without_final_result(controller):
    with controller.sessions.begin() as db:
        account = Account(name="reward crash", expected_uid="501")
        db.add(account)
        db.flush()
        controller.enqueue(db, account.id, "cloud_time", {})
    completed = await drain(controller, 1)
    assert completed[0].status == "failed"
    assert completed[0].result["code"] == "worker_exit"
    recovered = completed[0].result["steps"]
    assert recovered[0]["verified"]
    assert recovered[0]["details"]["stamina_spent"] == 40
    assert recovered[0]["details"]["claims"][0]["after"] == 40


@pytest.mark.parametrize("kind", ["target_skipped", "plan_fallback"])
def test_unavailable_target_events_retain_structured_details(controller, kind):
    events = queue.Queue()
    details = (
        {"target_name": "未解锁周本", "reason": "尚未解锁"}
        if kind == "target_skipped"
        else {"from": "cultivation", "to": "default"}
    )
    events.put({"type": kind, "details": details})
    with controller.sessions.begin() as db:
        account = Account(name="unavailable")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        controller.drain_events(db, run, {"events": events})
        event = db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc())
        ).first()
        assert event.details == {kind: details}
        assert event.message


def test_schedule_misfires_coalesce(controller):
    now = time.time()
    with controller.sessions.begin() as db:
        account = Account(name="scheduled")
        db.add(account)
        db.flush()
        db.add(
            Schedule(
                account_id=account.id,
                task_id="daily_routine",
                params={},
                cron="* * * * *",
                enabled=True,
                next_run_at=now - 86400,
            )
        )
    with controller.sessions.begin() as db:
        controller.schedules_due(db, now)
        controller.schedules_due(db, now)
    with controller.sessions() as db:
        assert len(list(db.scalars(select(Run)))) == 1
        assert db.scalar(select(Schedule.next_run_at)) > now


def test_combat_switch_and_special_events_keep_reason_and_confirmation(controller):
    events = queue.Queue()
    detail = {"kind": "switch_confirmed", "slot": 3, "cause": "reaction"}
    events.put({"type": "combat_event", "message": "已确认换人", "details": detail})
    with controller.sessions.begin() as db:
        account = Account(name="combat event")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        controller.drain_events(db, run, {"events": events})
        event = db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc())
        ).first()
        assert event.message == "已确认换人" and event.details == {"combat_event": detail}


def test_metric_samples_are_aggregated_and_final_snapshot_is_durable(controller, monkeypatch):
    stamp = [10.0]
    monkeypatch.setattr("cloud_nte.orchestration.controller.time.monotonic", lambda: stamp[0])
    with controller.sessions.begin() as db:
        account = Account(name="metrics")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        for number in range(600):
            controller.record_metrics(db, run.id, {"ocr_ms": number, "screenshot_ms": 40})
        snapshots = list(db.scalars(select(RunEvent).where(RunEvent.message == "运行诊断摘要")))
        assert len(snapshots) == 1
        assert snapshots[0].details["runtime_metrics"]["sample_count"] == 1
        stamp[0] = 21.0
        controller.record_metrics(db, run.id, {"tree_rss_mb": 1000, "cgroup_memory_mb": 820, "cgroup_limit_mb": 3072})
        controller.finish(db, run, {"status": "failed", "code": "worker_exit"})
        assert run.result["runtime_metrics"]["sample_count"] == 601
        assert run.result["runtime_metrics"]["latest"]["ocr_ms"] == 599
        assert run.result["runtime_metrics"]["latest"]["cgroup_limit_mb"] == 3072
        assert run.result["runtime_metrics"]["summary"]["cgroup_memory_mb"]["max"] == 820
        assert run.result["runtime_metrics"]["summary"]["ocr_ms"] == {
            "count": 600,
            "mean": 299.5,
            "max": 599,
        }
        assert run.result["code"] == "worker_exit" and "steps" not in run.result
        assert (
            len(list(db.scalars(select(RunEvent).where(RunEvent.message == "运行诊断摘要")))) == 3
        )
        next_run = controller.enqueue(db, account.id, "cloud_time", {})
        controller.record_metrics(db, next_run.id, {"ocr_ms": 3})
        controller.finish(db, next_run, {"status": "succeeded"})
        assert next_run.result["runtime_metrics"]["sample_count"] == 1
        assert next_run.result["runtime_metrics"]["latest"] == {"ocr_ms": 3}


def test_terminal_failure_event_includes_safe_browser_diagnostics(controller):
    with controller.sessions.begin() as db:
        account = Account(name="diagnosis")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        controller.finish(db, run, {
            "status": "failed", "code": "game_frame_capture_failed",
            "details": {"stage": "execute_task", "execution_phase": "return_from_stamina_screen",
                        "browser_operation": "Page.screenshot", "capture_attempts": 2,
                        "screenshot_source": "last_verified_frame", "raw_message": "internal trace"},
            "evidence": {"game_task_failed": "guide.png"},
        })
        event = db.scalars(select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.level == "error")).one()
        assert event.details == {
            "status": "failed", "code": "game_frame_capture_failed", "stage": "execute_task",
            "execution_phase": "return_from_stamina_screen", "browser_operation": "Page.screenshot",
            "capture_attempts": 2, "screenshot_source": "last_verified_frame", "screenshot": "guide.png",
        }


def test_phase_events_keep_human_progress_separate_from_diagnostics(controller):
    events = queue.Queue()
    details = {"phase": "recovering", "step": "stamina", "target_name": "副本"}
    events.put({"type": "task_phase", "message": "正在恢复到地图", "details": details})
    with controller.sessions.begin() as db:
        account = Account(name="phase")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "cloud_time", {})
        controller.drain_events(db, run, {"events": events})
        event = db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc())
        ).first()
        assert event.message == "正在恢复到地图"
        assert event.level == "info" and event.details == {"task_phase": details}
        assert controller.metrics["task_phase"]["phase"] == "recovering"


def test_schedule_timezone_is_independent_of_host():
    zone = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 11, 14, 8, 59, tzinfo=zone).timestamp()
    expected = datetime(2026, 11, 14, 9, 0, tzinfo=zone).timestamp()
    assert next_occurrence("0 9 * * *", "Asia/Shanghai", before) == expected
