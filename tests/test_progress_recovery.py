import queue
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.orchestration.controller import Controller


@pytest.fixture
def controller(settings):
    settings.prepare()
    engine, sessions = make_database(settings.database_url)
    yield Controller(settings, sessions)
    engine.dispose()


def claim(before=80, after=40):
    return {
        "target_name": "小心鸽子",
        "cost": 40,
        "before": before,
        "after": after,
        "capacity": 360,
        "reward_verified": True,
    }


def add_running(controller, events):
    with controller.sessions.begin() as db:
        account = Account(name="recovery")
        db.add(account)
        db.flush()
        run = controller.enqueue(db, account.id, "daily_routine", {})
        run.status = "running"
        for details in events:
            controller.event(db, run.id, "已确认的操作", details=details)
        return run.id


def reward_event(receipt=None, **changes):
    return {
        "step": "stamina_claim",
        "status": "succeeded",
        "verified": True,
        "details": receipt or claim(),
        **changes,
    }


def all_claims(result):
    return [
        item
        for step in result.get("steps", [])
        for item in step.get("details", {}).get("claims", [])
    ]


def test_restart_recovers_diagnostics_without_inventing_reward_receipts(controller):
    metrics = {"sample_count": 55, "latest": {"ocr_ms": 40}}
    combat = {"elapsed_seconds": 30, "performance": {"hud_hz": 10}}
    run_id = add_running(controller, [{"runtime_metrics": metrics}, {"combat_summary": combat}])
    controller.recover()
    with controller.sessions() as db:
        run = db.get(Run, run_id)
        assert run.status == "interrupted"
        assert run.result["runtime_metrics"] == metrics
        assert run.result["combat_reports"][0]["combat"] == combat
        assert "steps" not in run.result


@pytest.mark.parametrize("ending", ["restart", "worker_exit", "cancelled"])
def test_terminal_state_retains_previously_committed_rewards(controller, ending):
    run_id = add_running(controller, [reward_event()])
    if ending == "restart":
        controller.recover()
    else:
        with controller.sessions.begin() as db:
            run = db.get(Run, run_id)
            run.cancel_requested = ending == "cancelled"
            controller.finish(db, run, {"status": "failed", "code": "worker_exit"})
    with controller.sessions() as db:
        run = db.get(Run, run_id)
        assert (
            run.status
            == {"restart": "interrupted", "worker_exit": "failed", "cancelled": "cancelled"}[ending]
        )
        assert all_claims(run.result) == [claim()]
        assert len(list(db.scalars(select(RunEvent).where(RunEvent.run_id == run_id)))) >= 3


def test_final_step_and_receipt_event_are_not_counted_twice(controller):
    step = {
        "step": "stamina",
        "name": "体力",
        "status": "succeeded",
        "verified": True,
        "message": "已领取",
        "details": {"claims": [claim()], "stamina_spent": 40},
    }
    run_id = add_running(controller, [reward_event(), step])
    with controller.sessions.begin() as db:
        result = {"status": "succeeded", "steps": [step]}
        original = deepcopy(result)
        controller.finish(db, db.get(Run, run_id), result)
        assert result == original
    controller.recover()
    with controller.sessions() as db:
        result = db.get(Run, run_id).result
        assert all_claims(result) == [claim()]
        assert result == original


def test_partial_final_result_recovers_only_missing_receipt(controller):
    second = claim(40, 0)
    run_id = add_running(controller, [reward_event(), reward_event(second)])
    with controller.sessions.begin() as db:
        run = db.get(Run, run_id)
        controller.finish(
            db, run, {"status": "failed", "details": {"claims": [claim()], "stamina_spent": 40}}
        )
        assert all_claims(run.result) == [second]
        assert run.result["details"]["claims"] == [claim()]
        # Reapplying recovery must not duplicate reconstructed receipts.
        controller.finish(db, run, run.result)
        assert all_claims(run.result) == [second]


def test_recovery_restores_step_status_without_upgrading_unverified_events(controller):
    coffee = {
        "step": "coffee",
        "status": "succeeded",
        "verified": True,
        "message": "营收奖励已确认",
        "details": {"observed_pending": 1234},
    }
    skipped = {
        "step": "gifts",
        "status": "skipped",
        "verified": False,
        "message": "未配置赠礼目标",
        "details": {},
    }
    run_id = add_running(
        controller,
        [
            coffee,
            skipped,
            reward_event(verified=False),
            reward_event({**claim(), "reward_verified": False}),
        ],
    )
    controller.recover()
    with controller.sessions() as db:
        result = db.get(Run, run_id).result
        assert not all_claims(result)
        steps = {step["step"]: step for step in result["steps"]}
        assert steps["coffee"]["verified"]
        assert steps["gifts"]["status"] == "skipped" and not steps["gifts"]["verified"]


def test_receipts_from_other_runs_are_never_recovered(controller):
    add_running(controller, [reward_event()])
    empty_id = add_running(controller, [])
    controller.recover()
    with controller.sessions() as db:
        assert not all_claims(db.get(Run, empty_id).result)


@pytest.mark.parametrize("gift_count", [1, 2, 3])
def test_gift_and_city_receipts_survive_without_claiming_zero_vitality_reward(
    controller, gift_count
):
    gift = {
        "character": "测试角色",
        "gift": "普通礼物",
        "count": gift_count,
        "verified": True,
        "daily_before": 10,
        "daily_after": 10 - gift_count,
        "character_before": 3,
        "character_after": 3 - gift_count,
    }
    city = {
        "stage_name": "1-1",
        "before": 6,
        "after": 2,
        "cost": 4,
        "settlement_verified": True,
        "reward_verified": True,
    }
    events = [
        {"step": "gift_claim", "status": "succeeded", "verified": True, "details": gift},
        {"step": "city_round", "status": "succeeded", "verified": True, "details": city},
        {
            "step": "city_round",
            "status": "succeeded",
            "verified": True,
            "details": {**city, "before": 0, "after": 0, "cost": 0, "reward_verified": False},
        },
    ]
    run_id = add_running(controller, events)
    controller.recover()
    with controller.sessions() as db:
        steps = db.get(Run, run_id).result["steps"]
        assert [g for s in steps for g in s["details"].get("gifts_sent", [])] == [gift]
        assert any(f"赠送 {gift_count} 份" in s["message"] for s in steps)
        assert [r for s in steps for r in s["details"].get("city_rounds", [])] == [city]


async def test_shutdown_flushes_receipt_arriving_after_last_tick(controller):
    class Channel(queue.Queue):
        def close(self):
            pass

        def cancel_join_thread(self):
            pass

    run_id = add_running(controller, [])
    events = Channel()
    process = SimpleNamespace(is_alive=lambda: False)

    def finish_worker(timeout):
        events.put({"type": "step_result", "message": "已确认领奖", "details": reward_event()})
        events.put(
            {
                "type": "result",
                "result": {"status": "cancelled", "evidence": {"reward": "proof.png"}},
            }
        )

    process.join = finish_worker
    controller.active = {
        "run_id": run_id,
        "events": events,
        "commands": Channel(),
        "process": process,
        "cancel": Mock(),
        "guard": Mock(),
    }
    await controller.stop()
    with controller.sessions() as db:
        run = db.get(Run, run_id)
        assert run.status == "interrupted"
        assert all_claims(run.result) == [claim()]
        assert run.result["evidence"] == {"reward": "proof.png"}
    assert controller.active is None


def test_combat_summary_and_recovery_remain_structured_events(controller):
    run_id = add_running(controller, [])
    events = queue.Queue()
    performance = {"hud_hz": 9.5, "ocr_calls": 5}
    recovery = {"method": "teleport", "destination": "维特海默塔"}
    events.put({"type": "combat_summary", "details": {"performance": performance}})
    events.put({"type": "combat_recovery", "details": recovery})
    with controller.sessions.begin() as db:
        controller.drain_events(db, db.get(Run, run_id), {"events": events})
    with controller.sessions() as db:
        records = list(db.scalars(select(RunEvent).where(RunEvent.run_id == run_id)))
        assert any(
            e.details.get("combat_summary", {}).get("performance") == performance for e in records
        )
        assert any(e.details.get("combat_recovery") == recovery for e in records)
        assert all(e.message for e in records)


def test_duplicate_values_preserve_receipt_multiplicity(controller):
    run_id = add_running(controller, [reward_event(), reward_event()])
    controller.recover()
    with controller.sessions() as db:
        assert all_claims(db.get(Run, run_id).result) == [claim(), claim()]
