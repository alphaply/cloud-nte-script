from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import acceptance_probe as acceptance
from cloud_nte.routine import FarmTarget, RoutineConfig


@pytest.fixture
def setup(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(acceptance, "time", SimpleNamespace(monotonic=lambda: clock.now))
    calls, events = [], []

    async def capture(label):
        calls.append(label)
        return label + ".png"

    async def fight(*args, **kwargs):
        clock.now += 10
        return {"cleared": True, "elapsed_seconds": 10}

    async def approach(*args, **kwargs):
        clock.now += 3

    async def goto(game, target):
        return {
            "target_name": target.target_name,
            "arena_name": target.target_name,
            "reward_cost": 60 if target.category in {"weekly", "hunter"} else 40,
            "stamina": 200,
        }

    async def abandon(*args):
        calls.append("cleanup")

    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=events.append),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        press=AsyncMock(),
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        capture_evidence=AsyncMock(side_effect=capture),
    )
    patches = [
        (acceptance.automatic_combat, "prepare", AsyncMock()),
        (acceptance.navigation, "goto_domain", AsyncMock(side_effect=goto)),
        (
            acceptance.navigation,
            "enter_domain",
            AsyncMock(return_value={"entry_phases": ["battle"]}),
        ),
        (acceptance.navigation, "open_domain_entry", AsyncMock()),
        (acceptance.weekly, "read_allowance", AsyncMock(return_value=3)),
        (acceptance.weekly, "open_entry", AsyncMock(return_value=3)),
        (acceptance.weekly, "enter_weekly", AsyncMock(return_value={"mode": "solo"})),
        (acceptance.weekly, "boss_encounter", AsyncMock(side_effect=fight)),
        (acceptance.combat, "fight", AsyncMock(side_effect=fight)),
        (acceptance.targets, "approach_treasure", AsyncMock(side_effect=approach)),
        (acceptance.farming, "abandon_domain", AsyncMock(side_effect=abandon)),
        (
            acceptance.farming,
            "claim_domain",
            AsyncMock(side_effect=AssertionError("must not claim")),
        ),
        (
            acceptance.weekly,
            "weekly_round",
            AsyncMock(side_effect=AssertionError("must not claim")),
        ),
    ]
    for module, name, replacement in patches:
        monkeypatch.setattr(module, name, replacement)
    return game, clock, calls


@pytest.mark.parametrize("category", sorted(acceptance.farming.NORMAL_DOMAINS | {"weekly"}))
async def test_all_domain_categories_stop_at_verified_reward_dialog(setup, category):
    game, _, calls = setup
    result = await acceptance.probe(
        game, FarmTarget(category=category, target_name="目标"), RoutineConfig()
    )
    assert result["combat"] == {"cleared": True, "elapsed_seconds": 10}
    assert result["combat_seconds"] == 10 and result["reward_dialog_seconds"] == 3
    assert result["total_seconds"] == 13
    assert result["reward_dialog_verified"]
    assert not result["claim_submitted"] and not result["reward_verified"]
    game.wait_text.assert_any_await("领取奖励", (0.3, 0.28, 0.4, 0.14))
    game.wait_text.assert_any_await("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
    game.click_text.assert_not_awaited()
    assert calls == ["acceptance_combat_finished", "acceptance_reward_dialog"]
    acceptance.farming.abandon_domain.assert_not_awaited()
    acceptance.farming.claim_domain.assert_not_awaited()
    acceptance.weekly.weekly_round.assert_not_awaited()
    if category == "weekly":
        assert acceptance.weekly.enter_weekly.await_args.args[2] == 3
        assert acceptance.weekly.enter_weekly.await_args.kwargs["allow_zero"]
        assert result["weekly_remaining"] == result["entry_allowance"] == 3


@pytest.mark.parametrize("combat_only", [False, True])
async def test_exhausted_weekly_combat_is_retained_without_searching_nonexistent_reward(
    setup, combat_only
):
    game, _, calls = setup
    acceptance.weekly.read_allowance.return_value = 0
    acceptance.weekly.enter_weekly.return_value = {
        "mode": "solo",
        "entry_phases": ["weekly_exhausted", "unknown", "battle"],
    }
    result = await acceptance.probe(
        game,
        FarmTarget(category="weekly", target_name="贵腐巢母"),
        RoutineConfig(),
        combat_only=combat_only,
    )
    assert result["weekly_remaining"] == result["entry_allowance"] == 0
    assert result["combat"]["cleared"] and result["combat_seconds"] == 10
    assert result["status"] == "skipped" and result["reason"] == "weekly_rewards_exhausted"
    assert result["reward_dialog_available"] is False
    assert not result["claim_submitted"] and not result["reward_verified"]
    assert not result["reward_dialog_verified"] and result["reward_dialog_seconds"] == 0
    assert result["total_seconds"] == 10
    assert calls == ["acceptance_combat_finished"]
    acceptance.targets.approach_treasure.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()
    acceptance.farming.claim_domain.assert_not_awaited()
    acceptance.weekly.weekly_round.assert_not_awaited()
    game.press.assert_not_awaited()
    game.click_text.assert_not_awaited()
    game.wait_text.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()


async def test_zero_allowance_does_not_turn_unconfirmed_combat_into_skipped_success(setup):
    game, _, _ = setup
    acceptance.weekly.read_allowance.return_value = 0
    acceptance.weekly.boss_encounter.side_effect = None
    acceptance.weekly.boss_encounter.return_value = {"cleared": False}
    with pytest.raises(TaskError) as error:
        await acceptance.probe(
            game, FarmTarget(category="weekly", target_name="贵腐巢母"), RoutineConfig()
        )
    assert error.value.code == "combat_result_unconfirmed"
    result = error.value.details["acceptance"]
    assert result["weekly_remaining"] == result["entry_allowance"] == 0
    assert result.get("reason") != "weekly_rewards_exhausted"
    acceptance.targets.approach_treasure.assert_not_awaited()


@pytest.mark.parametrize("category", ["weekly", "character_exp"])
async def test_entry_only_stops_before_party_confirmation_and_combat(setup, category):
    game, _, calls = setup
    result = await acceptance.probe(
        game, FarmTarget(category=category, target_name="目标"), RoutineConfig(), entry_only=True
    )
    assert result["entry_only"] and not result["claim_submitted"]
    assert not result["reward_dialog_verified"] and result["combat"] is None
    assert calls == ["acceptance_entry"]
    acceptance.combat.fight.assert_not_awaited()
    acceptance.weekly.boss_encounter.assert_not_awaited()
    acceptance.navigation.enter_domain.assert_not_awaited()
    acceptance.weekly.enter_weekly.assert_not_awaited()
    if category == "weekly":
        game.click_text.assert_awaited_once_with("进入", (0.8, 0.87, 0.14, 0.08))
    else:
        acceptance.navigation.open_domain_entry.assert_awaited_once()


async def test_reward_failure_preserves_completed_combat_and_evidence_before_cleanup(setup):
    game, _, calls = setup
    original = TaskError("game_page_not_recognized", "reward not visible")
    game.wait_text.side_effect = original
    with pytest.raises(TaskError) as error:
        await acceptance.probe(
            game, FarmTarget(category="weekly", target_name="贵腐巢母"), RoutineConfig()
        )
    assert error.value is original
    result = error.value.details["acceptance"]
    assert result["combat"]["cleared"] and result["combat_seconds"] == 10
    assert result["reward_dialog_seconds"] == 3 and result["total_seconds"] == 13
    assert result["failed_phase"] == "reward_dialog"
    assert not result["claim_submitted"] and not result["reward_dialog_verified"]
    assert calls == ["acceptance_combat_finished", "acceptance_failed", "cleanup"]
    game.click_text.assert_not_awaited()


async def test_cleanup_error_does_not_hide_original_diagnostic_failure(setup):
    game, _, _ = setup
    original = TaskError("combat_timeout", "battle timed out", details={"combat": {"attacks": 7}})
    acceptance.combat.fight.side_effect = original
    acceptance.farming.abandon_domain.side_effect = TaskError(
        "unexpected_game_page", "leave failed"
    )
    with pytest.raises(TaskError) as error:
        await acceptance.probe(game, FarmTarget(target_name="合订本"), RoutineConfig())
    assert error.value is original
    assert error.value.details["acceptance"]["combat"] == {"attacks": 7}
    assert error.value.details["acceptance"]["cleanup_error"] == "unexpected_game_page"


async def test_transport_failure_cannot_send_cleanup_input(setup):
    game, _, _ = setup
    acceptance.combat.fight.side_effect = TaskError("video_stalled", "stalled")
    with pytest.raises(TaskError):
        await acceptance.probe(game, FarmTarget(target_name="合订本"), RoutineConfig())
    acceptance.farming.abandon_domain.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_unconfirmed_combat_cannot_approach_reward(setup):
    game, _, _ = setup
    acceptance.combat.fight.side_effect = None
    acceptance.combat.fight.return_value = {"cleared": False}
    with pytest.raises(TaskError) as error:
        await acceptance.probe(game, FarmTarget(target_name="合订本"), RoutineConfig())
    assert error.value.code == "combat_result_unconfirmed"
    acceptance.targets.approach_treasure.assert_not_awaited()


async def test_combat_only_keeps_cleared_instance_without_approach_or_claim(setup):
    game, _, calls = setup
    result = await acceptance.probe(
        game, FarmTarget(target_name="合订本"), RoutineConfig(), combat_only=True
    )
    assert result["combat_only"] and result["combat"]["cleared"]
    assert not result["claim_submitted"] and not result["reward_dialog_verified"]
    assert calls == ["acceptance_combat_finished"]
    acceptance.targets.approach_treasure.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_reward_resume_requires_fresh_victory_before_moving(setup):
    from cloud_nte.game.inspection_actions import reward_probe

    game, _, _ = setup
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "not cleared")
    with pytest.raises(TaskError):
        await reward_probe(game, {})
    acceptance.targets.approach_treasure.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_explicit_retention_reports_reward_failure_and_never_restarts_cleared_fight(setup):
    game, _, calls = setup
    acceptance.targets.approach_treasure.side_effect = TaskError(
        "treasure_unreachable", "lost waypoint", details={"waypoints": []}
    )
    result = await acceptance.probe(
        game, FarmTarget(target_name="合订本"), RoutineConfig(), keep_cleared_on_failure=True
    )
    assert result["status"] == "failed" and result["cleared_instance_retained"]
    assert result["failure_code"] == "treasure_unreachable"
    assert not result["reward_dialog_verified"] and not result["claim_submitted"]
    assert calls == ["acceptance_combat_finished", "acceptance_failed"]
    acceptance.farming.abandon_domain.assert_not_awaited()
    assert acceptance.combat.fight.await_count == 1


async def test_reward_resume_opens_dialog_without_submit_or_exit(setup):
    from cloud_nte.game.inspection_actions import reward_probe

    game, _, _ = setup
    result = await reward_probe(game, {})
    assert result["reward_dialog_verified"] and not result["claim_submitted"]
    game.press.assert_awaited_once_with("f", settle=0.4)
    game.click_text.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()


async def test_hunter_preserves_combat_when_dialog_approach_fails(setup, monkeypatch):
    from cloud_nte.game import hunter_combat, hunter_rewards

    game, _, _ = setup
    hunter_probe = AsyncMock(return_value={"combat": {"cleared": True, "elapsed_seconds": 7}})
    monkeypatch.setattr(hunter_combat, "combat_probe", hunter_probe)
    monkeypatch.setattr(
        hunter_rewards,
        "inspect_reward",
        AsyncMock(side_effect=TaskError("hunter_reward_unreachable", "cannot approach")),
    )
    from cloud_nte.game import recovery

    monkeypatch.setattr(recovery, "teleport_nearby_tower", AsyncMock())
    with pytest.raises(TaskError) as error:
        await acceptance.probe(
            game, FarmTarget(category="hunter", target_name="音霸魔王"), RoutineConfig()
        )
    result = error.value.details["acceptance"]
    assert result["combat"]["cleared"] and result["combat_seconds"] == 7
    assert not result["claim_submitted"] and result["failed_phase"] == "reward_dialog"
    assert hunter_probe.await_args.kwargs["open_reward"] is False
