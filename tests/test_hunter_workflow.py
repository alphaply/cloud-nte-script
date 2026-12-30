from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.stamina import hunter, hunter_combat
from cloud_nte.game.modules.stamina.budget import StaminaLedger, run_ledger
from cloud_nte.planning.routine import CombatConfig, FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize("image,expected", [("hunter_rider_backlit_exit", True), ("hunter_rider_world_hud", False)])
def test_rider_arena_exit_over_bright_scenery(image, expected):
    import numpy as np

    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[:96, :134] = load_template(Path(f"tests/fixtures/{image}.png"))
    assert hunter_combat.hunter_arena_visible(SimpleNamespace(pixels=pixels)) is expected


@pytest.mark.parametrize("next_arena,moved,expected_limits", [
    (True, .5, [4.5, 4.0]), (False, .5, [4.5]), (True, 4.5, [4.5]),
])
async def test_arena_approach_rechecks_missing_hud_while_stopped(monkeypatch, next_arena, moved, expected_limits):
    from cloud_nte.game.common.movement import HoldResult

    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), frame=AsyncMock(return_value=next_arena))
    observer = SimpleNamespace(read_encounter=AsyncMock(return_value=(0, 1)))
    limits = []

    async def approach(game, probe, *, max_seconds, lease_seconds):
        limits.append(max_seconds)
        return HoldResult("matched", value=await probe(len(limits) == 2), moved=moved)

    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", bool)
    monkeypatch.setattr(hunter_combat, "hold_forward_until", approach)
    if next_arena:
        await hunter_combat.approach_arena_boss(game, observer)
        observer.read_encounter.assert_awaited_once()
    else:
        with pytest.raises(TaskError) as error:
            await hunter_combat.approach_arena_boss(game, observer)
        assert error.value.code == "hunter_arena_unconfirmed"
        observer.read_encounter.assert_not_awaited()
    assert limits == expected_limits


@pytest.mark.parametrize("named_boss", [(0, 1), None])
async def test_arena_approach_checks_late_nameplate_without_walking_again(monkeypatch, named_boss):
    from cloud_nte.game.common.movement import HoldResult

    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), frame=AsyncMock(return_value=True))
    samples = [None, named_boss] if named_boss else [None] * 4
    observer = SimpleNamespace(read_encounter=AsyncMock(side_effect=samples))
    walk = AsyncMock(return_value=HoldResult("distance_exhausted", moved=4.5))
    monkeypatch.setattr(hunter_combat, "hold_forward_until", walk)
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", bool)

    if named_boss:
        await hunter_combat.approach_arena_boss(game, observer)
    else:
        with pytest.raises(TaskError) as error:
            await hunter_combat.approach_arena_boss(game, observer)
        assert error.value.code == "hunter_arena_boss_unconfirmed"
    walk.assert_awaited_once()
    assert game.frame.await_count == observer.read_encounter.await_count == len(samples)


@pytest.mark.parametrize("drop_at", [0, 4, 12, None])
async def test_scan_arena_drop_observes_every_turn_including_the_last(monkeypatch, drop_at):
    import numpy as np

    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep

    frame = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))
    game = SimpleNamespace(frame=AsyncMock(return_value=frame))
    count = 0

    async def rotate(sweep, game, still_searching):
        nonlocal count
        count += 1
        sweep.attempts += 1

    monkeypatch.setattr(CameraSweep, "reward_step", rotate)
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda _: True)
    monkeypatch.setattr(hunter_combat, "interaction_key_visible", lambda _: False)
    monkeypatch.setattr(hunter_combat, "reward_waypoint", lambda _: count == drop_at)
    assert await hunter_combat.scan_arena_drop(game) is (drop_at is not None)
    assert count == (12 if drop_at is None else drop_at)
    assert game.frame.await_count == count + 1


@pytest.fixture
def workflow(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(), frame=AsyncMock(return_value=None), browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    )
    target = FarmTarget(category="hunter", target_name="音霸魔王")
    config, ledger = RoutineConfig(), StaminaLedger(60, 0)
    info = {"target_name": target.target_name, "reward_cost": 60, "stamina": 251}
    monkeypatch.setattr(
        hunter, "combat_probe", AsyncMock(return_value={"entry": info, "combat": {"cleared": True}})
    )
    monkeypatch.setattr(hunter, "teleport_nearby_tower", AsyncMock())

    async def claim(_, entry, budget, **kwargs):
        receipt = {
            "target_name": target.target_name,
            "cost": 60,
            "before": 251,
            "after": 191,
            "reward_verified": True,
        }
        budget.confirm(251, 191, 60, reward_seen=True)
        budget.receipts.append(receipt)
        entry["confirmed_claim"] = receipt
        return receipt

    monkeypatch.setattr(hunter, "claim_reward", AsyncMock(side_effect=claim))
    return game, target, config, ledger


async def test_verified_route_uses_shared_budget_and_one_claim(workflow):
    result = await hunter.hunter_round(*workflow)
    assert result["reward_verified"] and workflow[3].spent == 60
    hunter.claim_reward.assert_awaited_once()
    hunter.teleport_nearby_tower.assert_awaited_once()


async def test_confirmed_claim_survives_failed_retreat(workflow, monkeypatch):
    hunter.teleport_nearby_tower.side_effect = TaskError("recovery_tower_missing", "missing")
    monkeypatch.setattr(hunter, "teleport_owner_tower",
                        AsyncMock(side_effect=TaskError("owner_teleport_missing", "missing")))
    with pytest.raises(TaskError) as error:
        await hunter.hunter_round(*workflow)
    assert error.value.code == "hunter_exit_unconfirmed"
    assert error.value.details["confirmed_claim"]["reward_verified"]
    assert workflow[3].spent == 60
    hunter.claim_reward.assert_awaited_once()


async def test_ambiguous_debit_stops_round_and_other_stamina_steps(workflow):
    game, _, config, _ = workflow
    game.ctx.hunter_claim_submission = {"before": 251, "reward_verified": False}
    with pytest.raises(TaskError, match="结果待核对"):
        await hunter.hunter_round(*workflow)
    hunter.combat_probe.assert_not_awaited()
    with pytest.raises(TaskError, match="停止后续"):
        run_ledger(game, config)


@pytest.mark.parametrize("still_open", [False, True])
async def test_unsubmitted_reward_is_cancelled_before_retreat(workflow, monkeypatch, still_open):
    game, *_ = workflow
    game.capture_evidence = AsyncMock(return_value="reward.png")
    game.find = AsyncMock(side_effect=[SimpleNamespace(x=.39, y=.66), SimpleNamespace(x=.61, y=.66)])
    game.tap = AsyncMock()
    monkeypatch.setattr(hunter, "panel_visible", AsyncMock(side_effect=[True, still_open]))
    hunter.claim_reward.side_effect = TaskError("reward_cost_changed", "领奖费用不符")
    with pytest.raises(TaskError, match="领奖费用不符") as exc:
        await hunter.hunter_round(*workflow)
    game.tap.assert_awaited_once_with(.39, .66)
    assert exc.value.details["reward_screenshot"] == "reward.png"
    if still_open:
        assert exc.value.details["retreat_error"] == "hunter_dialog_still_open"
        hunter.teleport_nearby_tower.assert_not_awaited()
    else:
        assert exc.value.code == "reward_cost_changed"
        hunter.teleport_nearby_tower.assert_awaited_once()


async def test_missing_balance_after_submit_is_fatal_and_never_replayed(workflow):
    async def unclear(game, *args, **kwargs):
        game.ctx.hunter_claim_submission = {"claim_submitted": True, "reward_verified": False}
        raise TaskError("stamina_unreadable", "unknown")

    hunter.claim_reward.side_effect = unclear
    with pytest.raises(TaskError) as error:
        await hunter.hunter_round(*workflow)
    assert error.value.code == "hunter_claim_unconfirmed"
    assert error.value.details["original_code"] == "stamina_unreadable"
    hunter.claim_reward.assert_awaited_once()
    hunter.teleport_nearby_tower.assert_not_awaited()


@pytest.mark.parametrize("error_code", ["domain_locked", "provider_network_error"])
async def test_unavailable_target_or_disconnected_video_does_not_send_retreat_inputs(
    workflow, error_code
):
    hunter.combat_probe.side_effect = TaskError(error_code, "stop", details={"safe_to_skip": True})
    with pytest.raises(TaskError) as error:
        await hunter.hunter_round(*workflow)
    assert error.value.code == error_code
    hunter.claim_reward.assert_not_awaited()
    hunter.teleport_nearby_tower.assert_not_awaited()


async def test_blank_target_never_navigates_or_spends(workflow):
    game, _, config, ledger = workflow
    assert hunter.supported(FarmTarget(category="hunter", target_name="黑之书"))
    with pytest.raises(TaskError) as error:
        await hunter.hunter_round(
            game, FarmTarget(category="hunter", target_name="  "), config, ledger
        )
    assert error.value.code == "hunter_unverified_target"
    hunter.combat_probe.assert_not_awaited()


async def test_farming_dispatches_dynamic_named_hunter_in_plan_order(monkeypatch, mock_opening_heal):
    from cloud_nte.game.modules.stamina import farming

    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock(), emit=Mock()))
    config = RoutineConfig(
        prefer_game_cultivation=False,
        stamina_budget=60,
        default_targets=[
            FarmTarget(category="hunter", target_name="未知追猎目标"),
            FarmTarget(category="hunter", target_name="音霸魔王"),
        ],
    )

    async def claim(game, target, config, ledger):
        assert target.target_name == "未知追猎目标"
        ledger.confirm(251, 191, 60, reward_seen=True)
        return {"target_name": target.target_name, "cost": 60, "reward_verified": True}

    monkeypatch.setattr(farming, "hunter_round", AsyncMock(side_effect=claim))
    monkeypatch.setattr(farming, "domain_round", AsyncMock())
    result = await farming.stamina(game, config)
    assert result.details["stamina_spent"] == 60
    assert result.details["unsupported_targets"] == []
    farming.hunter_round.assert_awaited_once()
    farming.domain_round.assert_not_awaited()


async def test_existing_fresh_drop_does_not_start_another_fight(monkeypatch):
    from cloud_nte.game.combat import automatic_combat
    from cloud_nte.game.common import navigation, recovery
    from cloud_nte.game.modules.stamina import hunter_rewards

    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock())
    monkeypatch.setattr(
        navigation,
        "goto_domain",
        AsyncMock(return_value={"target_name": "音霸魔王", "reward_cost": 60, "stamina": 251}),
    )
    monkeypatch.setattr(recovery, "recover_before_combat", AsyncMock())
    observer = SimpleNamespace(close=AsyncMock(), read_encounter=AsyncMock())
    monkeypatch.setattr(hunter_combat, "HunterObserver", lambda *args: observer)
    monkeypatch.setattr(hunter_combat, "reward_waypoint", lambda frame: object())
    monkeypatch.setattr(
        hunter_rewards, "inspect_reward", AsyncMock(return_value={"claim_submitted": False})
    )
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock()),
        frame=AsyncMock(
            side_effect=[SimpleNamespace(captured_at=1), SimpleNamespace(captured_at=2)]
        ),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    result = await hunter_combat.combat_probe(
        game,
        FarmTarget(category="hunter", target_name="音霸魔王"),
        CombatConfig(),
        open_reward=True,
        ledger=StaminaLedger(60, 0),
    )
    assert result["combat"] == {"skipped": True, "reason": "existing_drop"}
    assert not result["reward_verified"]
    observer.read_encounter.assert_not_awaited()
    hunter_rewards.inspect_reward.assert_awaited_once()


async def test_existing_drop_by_named_prompt_when_marker_hidden(monkeypatch):
    monkeypatch.setattr(hunter_combat, "reward_waypoint", lambda frame: None)
    monkeypatch.setattr(hunter_combat, "interaction_key_visible", lambda frame: True)
    prompt = AsyncMock(return_value=SimpleNamespace(text="收容"))
    monkeypatch.setattr(hunter_combat, "read_reward_prompt", prompt)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), frame=AsyncMock(side_effect=[
        SimpleNamespace(captured_at=t) for t in (1, 1, 2)
    ]))
    receipt = await hunter_combat.existing_drop(game, {"target_name": "音霸魔王"}, open_reward=False)
    assert receipt["combat"]["reason"] == "existing_drop"
    assert prompt.await_count == 2


@pytest.mark.parametrize("found", [True, False])
async def test_hunter_spawn_scan_stops_on_drop_or_restores_bearing(monkeypatch, found):
    from cloud_nte.game.common import targets

    receipt = {"combat": {"reason": "existing_drop"}}
    reads = AsyncMock(side_effect=[None, receipt] if found else [None] * 4)
    turn = AsyncMock()
    monkeypatch.setattr(hunter_combat, "existing_drop", reads)
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda frame: False)
    monkeypatch.setattr(targets, "turn", turn)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(move_relative=AsyncMock())),
                           frame=AsyncMock(return_value=SimpleNamespace()), map_ready=AsyncMock(return_value=True))
    result = await hunter_combat.search_existing_drop(game, {}, open_reward=False)
    assert bool(result) == found
    offsets = [call.args[1] * call.kwargs["bursts"] for call in turn.await_args_list]
    assert offsets == ([-360] if found else [-360, 720, -360])
