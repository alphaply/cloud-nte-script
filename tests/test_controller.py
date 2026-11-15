import asyncio
import queue
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from cloud_nte.controller import Controller, next_occurrence
from cloud_nte.db import make_database
from cloud_nte.models import Account, Run, RunEvent, Schedule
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
    assert completed[second_id].status == "succeeded"
    assert completed[second_id].started_at >= completed[first_id].finished_at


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
                task_id="cloud_time",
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


def test_schedule_timezone_is_independent_of_host():
    zone = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 11, 14, 8, 59, tzinfo=zone).timestamp()
    expected = datetime(2026, 11, 14, 9, 0, tzinfo=zone).timestamp()
    assert next_occurrence("0 9 * * *", "Asia/Shanghai", before) == expected
