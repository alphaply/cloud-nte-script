from datetime import datetime
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.core.schemas import ResourceObservation
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.planning import weekly_stop
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import activity_summary, observe_resource


def ts(value):
    return datetime.fromisoformat(value + "+08:00").timestamp()


def receipt(step="stamina_claim", **changes):
    data = {
        "target_name": "测试副本",
        "before": 100,
        "after": 60,
        "cost": 40,
        "reward_verified": True,
    }
    data.update(changes)
    return {"step": step, "status": "succeeded", "verified": True, "details": data}


def observation(resource, value, capacity, at):
    return {
        "account_observation": {
            "resource": resource,
            "value": value,
            "capacity": capacity,
            "source": "test_read",
            "observed_at": at,
        }
    }


def seed(client, account_id, rows, result=None):
    with client.app.state.sessions.begin() as db:
        run = Run(
            account_id=account_id,
            task_id="daily_routine",
            params={},
            status="failed",
            result=result,
        )
        db.add(run)
        db.flush()
        for at, detail in rows:
            db.add(RunEvent(run_id=run.id, created_at=at, message="test", details=detail))
        return run.id


def summary(client, account_id, now):
    with client.app.state.sessions() as db:
        return activity_summary(db, db.get(Account, account_id), now=now)


@pytest.mark.parametrize("regen,accepted", [(2, True), (3, True), (8, True), (9, False)])
def test_weekly_debit_and_limit_use_the_same_regeneration_tolerance(client, account, regen, accepted):
    after = 40 + regen
    ledger = StaminaLedger(120, 0)
    if accepted:
        assert ledger.confirm(100, after, 60, reward_seen=True) == after
    else:
        with pytest.raises(TaskError, match="扣除尚未确认"):
            ledger.confirm(100, after, 60, reward_seen=True)
    now = ts("2026-11-16T06:00:00")
    seed(client, account["id"], [(now, receipt("weekly_claim", cost=60, after=after))])
    total = summary(client, account["id"], now + 1)["weeks"][0]["totals"]
    assert total["stamina_spent"] == ledger.spent
    assert total["weekly_claims"] == int(accepted)
    config = RoutineConfig(weekly={"weekdays": [1], "start_weekday": 1, "weekly_limit": 1})
    assert bool(weekly_stop(config, 1, 2, total["weekly_claims"])) == accepted


def test_monday_reset_does_not_manufacture_three_weekly_rewards(client, account):
    # Explicit legacy clock. New installations refresh at 04:00.
    assert client.put(f"/api/v1/accounts/{account['id']}/advanced-settings", json={
        "execution": {"mode": "custom", "values": {"refresh_hour": 5}}
    }).is_success
    before, after = ts("2026-11-16T04:59:59"), ts("2026-11-16T05:00:00")
    seed(
        client,
        account["id"],
        [
            (before, observation("weekly_remaining", 0, 3, before)),
            (before, observation("activity", 100, 100, before)),
            (before, observation("stamina", 78, 360, before)),
        ],
    )
    previous = summary(client, account["id"], before)
    assert previous["weeks"][0]["week_start"] == "2026-11-09"
    assert previous["resources"][1]["value"] == 0
    current = summary(client, account["id"], after)
    assert current["weeks"][0]["week_start"] == "2026-11-16"
    assert current["next_week_at"] == ts("2026-11-23T05:00:00")
    weekly = current["resources"][1]
    assert weekly["value"] is None and weekly["last_value"] == 0 and weekly["needs_refresh"]
    assert current["resources"][3]["value"] is None  # daily activity also expired
    assert (
        current["resources"][0]["value"] == 78
    )  # a labelled observation, no regeneration estimate


def test_actual_confirmation_time_separates_a_run_across_week_boundary(client, account):
    # Explicit legacy clock. New installations refresh at 04:00.
    assert client.put(f"/api/v1/accounts/{account['id']}/advanced-settings", json={
        "execution": {"mode": "custom", "values": {"refresh_hour": 5}}
    }).is_success
    before, after = ts("2026-11-16T04:59:59"), ts("2026-11-16T05:00:01")
    seed(
        client,
        account["id"],
        [
            (after, {**receipt("weekly_claim", cost=60, after=40), "recorded_at": before}),
            (after, {**receipt(), "recorded_at": after}),
        ],
    )
    weeks = summary(client, account["id"], after + 1)["weeks"]
    assert weeks[0]["totals"]["stamina_spent"] == 40 and weeks[0]["totals"]["weekly_claims"] == 0
    assert weeks[1]["totals"]["stamina_spent"] == 60 and weeks[1]["totals"]["weekly_claims"] == 1
    assert weeks[1]["days"][-1]["game_date"] == "2026-11-15"


def test_confirmed_rewards_survive_failure_without_counting_final_results_twice(client, account):
    at = ts("2026-11-15T18:00:00")
    one = {**receipt(), "event_id": "same-confirmation"}
    seed(
        client,
        account["id"],
        [(at, one), (at, one), (at, {**one, "event_id": "next-confirmation"})],
        result={"status": "failed", "claims": [one["details"], one["details"]]},
    )
    total = summary(client, account["id"], at + 1)["weeks"][0]["totals"]
    assert total["stamina_claims"] == 2 and total["stamina_spent"] == 80


def test_other_account_and_rebound_identity_are_isolated(client, account):
    second = client.post("/api/v1/accounts", json={"name": "second", "expected_uid": "999"}).json()
    at = ts("2026-11-15T18:00:00")
    seed(client, second["id"], [(at, receipt())])
    seed(
        client,
        account["id"],
        [
            (at, {**receipt(), "account_uid": "999"}),
            (at, {**observation("stamina", 10, 360, at), "account_uid": "999"}),
        ],
    )
    data = summary(client, account["id"], at + 1)
    assert data["weeks"][0]["totals"]["stamina_spent"] == 0
    assert all(item["value"] is None for item in data["resources"])


def test_unverified_zero_vitality_and_invalid_debits_do_not_add_rewards(client, account):
    at = ts("2026-11-15T18:00:00")
    seed(
        client,
        account["id"],
        [
            (at, row)
            for row in [
                receipt(reward_verified=False),
                receipt(after=100),
                receipt(after=-1),
                receipt(
                    "city_round",
                    before=0,
                    after=0,
                    cost=0,
                    zero_vitality_probe=True,
                    settlement_verified=True,
                ),
                receipt("city_round", before=10, after=8, cost=2, settlement_verified=True),
                {
                    "step": "gift_claim",
                    "status": "succeeded",
                    "verified": True,
                    "details": {
                        "verified": True,
                        "count": 2,
                        "daily_before": 10,
                        "daily_after": 8,
                        "character_before": 3,
                        "character_after": 1,
                    },
                },
            ]
        ],
    )
    totals = summary(client, account["id"], at + 1)["weeks"][0]["totals"]
    assert totals == {
        "stamina_spent": 0,
        "stamina_claims": 0,
        "weekly_claims": 0,
        "vitality_spent": 2,
        "city_rounds": 1,
        "gifts_sent": 2,
    }


async def test_log_cleanup_keeps_resource_reads_and_confirmed_receipts(client, account):
    at = ts("2026-01-01T18:00:00")
    run = seed(
        client,
        account["id"],
        [
            (at, receipt()),
            (at, observation("vitality", 0, 700, at)),
            (at, {"tree_cpu_percent": 10}),
        ],
    )
    controller = client.app.state.controller
    await controller.cleanup_expired()
    with controller.sessions() as db:
        rows = list(db.scalars(select(RunEvent).where(RunEvent.run_id == run)))
    assert len(rows) == 2 and all("tree_cpu_percent" not in row.details for row in rows)


def test_api_is_typed_and_unknown_account_returns_not_found(client, account):
    data = client.get(f"/api/v1/accounts/{account['id']}/activity")
    assert (
        data.status_code == 200
        and len(data.json()["weeks"]) == 8
        and len(data.json()["resources"]) == 4
    )
    assert client.get("/api/v1/accounts/missing/activity").status_code == 404
    assert any(task["id"] == "account_status" for task in client.get("/api/v1/tasks").json())


def test_invalid_or_future_observations_do_not_replace_a_valid_read(client, account):
    at = ts("2026-11-15T18:00:00")
    seed(
        client,
        account["id"],
        [
            (at, observation("weekly_remaining", 1, 3, at)),
            (at, observation("weekly_remaining", 9, 3, at)),
            (at, observation("weekly_remaining", 3, 3, at + 300)),
        ],
    )
    assert summary(client, account["id"], at + 1)["resources"][1]["value"] == 1


def test_observation_publisher_reuses_read_values_without_ocr():
    game = SimpleNamespace(ctx=SimpleNamespace(emit=Mock()))
    observe_resource(game, "weekly_remaining", 0, 3, "weekly_guide")
    event = game.ctx.emit.call_args.args[0]
    assert (
        event["type"] == "account_observation"
        and ResourceObservation.model_validate(event["details"]).value == 0
    )


def test_controller_persists_valid_observations_and_rejects_invalid_ones(client, account):
    import time

    at = time.time()
    run_id = seed(client, account["id"], [])
    queue = Queue()
    queue.put(
        {
            "type": "account_observation",
            "details": observation("weekly_remaining", 2, 3, at)["account_observation"],
            "account_uid": account["expected_uid"],
        }
    )
    queue.put(
        {
            "type": "account_observation",
            "details": observation("weekly_remaining", 4, 3, at)["account_observation"],
        }
    )
    with client.app.state.sessions.begin() as db:
        client.app.state.controller.drain_events(db, db.get(Run, run_id), {"events": queue})
    assert summary(client, account["id"], at + 1)["resources"][1]["value"] == 2


async def test_read_status_task_only_opens_resource_pages(monkeypatch):
    from cloud_nte.game import runner
    from cloud_nte.game.common import navigation
    from cloud_nte.game.modules.city import city

    monkeypatch.setattr(runner, "read_allowance", AsyncMock(return_value=0))
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(80, 360)))
    monkeypatch.setattr(runner.daily, "read_activity", AsyncMock(return_value=70))
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_city_vitality", AsyncMock(return_value=0))
    game = SimpleNamespace(guide=AsyncMock(), capture_evidence=AsyncMock())
    result = await runner.inspect_account_status(game, object())
    assert result["resources"] == {
        "stamina": 80,
        "stamina_capacity": 360,
        "weekly_remaining": 0,
        "activity": 70,
        "vitality": 0,
    }
    game.guide.assert_awaited_once_with("activity")
    city.open_owner_selection.assert_not_awaited()


async def test_city_status_reads_shared_counter_without_travel_or_starting_game(monkeypatch):
    from cloud_nte.game.common.visual import TextHit
    from cloud_nte.game.modules.city import city

    monkeypatch.setattr(city, "open_city", AsyncMock())
    monkeypatch.setattr(city, "navigate_owner_cafe", AsyncMock())
    game = SimpleNamespace(
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        texts=AsyncMock(return_value=[TextHit("0/700", 0.99, 0.76, 0.15, 0.04, 0.02)]),
        ctx=SimpleNamespace(emit=Mock()),
    )
    assert await city.read_city_vitality(game) == 0
    city.navigate_owner_cafe.assert_not_awaited()
    game.tap.assert_awaited_once_with(0.527, 0.473)
    game.wait_text.assert_awaited_once_with("都市闲趣", (0.2, 0.1, 0.25, 0.1))
    game.texts.assert_awaited_once_with(city.LEISURE_VITALITY, fresh=True)
    assert game.ctx.emit.call_args.args[0]["details"]["source"] == "city_leisure"
