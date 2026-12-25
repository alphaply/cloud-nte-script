import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.inspection import actions
from cloud_nte.game.modules.stamina import diagnostics as acceptance
from cloud_nte.game.modules.stamina import reward_panel, weekly_reward
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError

F_PRESS = [{"type": "keydown", "key": "f"}, {"type": "keyup", "key": "f"}]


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
        ctx=SimpleNamespace(emit=events.append, run_id="test"),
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
    monkeypatch.setattr("cloud_nte.game.modules.stamina.weekly_reward.approach_weekly_reward",
                        acceptance.targets.approach_treasure)
    monkeypatch.setattr("cloud_nte.game.modules.stamina.reward_panel.panel_visible",
                        AsyncMock(return_value=False))
    return game, clock, calls


@pytest.mark.parametrize("category,name", [("character_exp", "合订本"), ("weekly", "墨菲克斯")])
async def test_probe_checks_party_only_after_travel_and_stops_before_entry(setup, category, name):
    game, _, _ = setup
    target = FarmTarget(category=category, target_name=name)
    config = RoutineConfig(combat_team_slot=4)

    async def blocked(_game, combat, *, team_slot):
        acceptance.navigation.goto_domain.assert_awaited_once_with(game, target)
        assert team_slot == 4 and combat == config.combat
        raise TaskError("party_open_failed", "未打开编队页面")

    acceptance.automatic_combat.prepare.side_effect = blocked
    with pytest.raises(TaskError, match="未打开编队") as error:
        await acceptance.probe(game, target, config, rehearse=True)
    assert error.value.details["acceptance"]["claim_submitted"] is False
    acceptance.automatic_combat.prepare.assert_awaited_once()
    acceptance.navigation.enter_domain.assert_not_awaited()
    acceptance.weekly.open_entry.assert_not_awaited()
    acceptance.weekly.enter_weekly.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()
    game.click_text.assert_not_awaited()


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


@pytest.fixture
def inquisitor_panel(setup, monkeypatch):
    game, _, _ = setup
    info = {"target_name": "审判官", "stamina": 103, "reward_cost": 60, "entry_allowance": 0}
    acceptance.navigation.goto_domain.side_effect = None
    acceptance.navigation.goto_domain.return_value = info
    acceptance.weekly.read_allowance.return_value = 0
    prompt = TextHit("炭团的谢礼", .99, .65, .54, .07, .03)
    monkeypatch.setattr(acceptance, "record_approach", AsyncMock(return_value=prompt))
    game.browser.page = SimpleNamespace(evaluate=AsyncMock(side_effect=[None, F_PRESS, None, []]))
    game.frame = AsyncMock(return_value=SimpleNamespace(captured_at=123))
    game.capture_evidence = AsyncMock(return_value="panel.png")
    game.tap = AsyncMock()
    game.find = AsyncMock(side_effect=lambda text, *a, **kw: TextHit(text, .99, .5, .4, .1, .02))
    rows = {
        (.36, .55, .28, .055): [
            TextHit("本周领取奖励次数：", .998, .47, .58, .1, .02),
            TextHit("0/3", .99, .55, .58, .03, .02),
        ],
        (.25, .58, .5, .14): [
            TextHit("60", .998, .46, .648, .02, .02),
            TextHit("领取", .994, .516, .648, .03, .02),
        ],
    }
    game.texts = AsyncMock(side_effect=rows.__getitem__)
    return game, info, rows


@pytest.mark.parametrize("counter,code", [("0/3", None), ("1/3", "weekly_allowance_changed"), ("", "reward_panel_unknown")])
async def test_inquisitor_rehearsal_compares_panel_counter_without_claiming(inquisitor_panel, counter, code):
    game, info, rows = inquisitor_panel
    rows[(.36, .55, .28, .055)][1] = TextHit(counter, .99, .55, .58, .03, .02)
    result = await acceptance.probe(
        game, FarmTarget(category="weekly", target_name="审判官"),
        RoutineConfig(stamina_budget=60), rehearse=True, inspect_weekly_reward=True,
    )
    assert result["combat"]["cleared"] and result["interaction"] == "炭团的谢礼"
    assert result["browser_boundary_events"] == F_PRESS and result["browser_input_after_panel"] == []
    assert not result["claim_submitted"] and not result["reward_verified"]
    if code:
        assert result["failure_code"] == code and result["cleared_instance_retained"]
        assert not result["reward_dialog_verified"] and "simulation" not in result
    else:
        assert result["reward_dialog_verified"] and result["last_safe_phase"] == "reward_panel"
        assert result["simulation"]["mock_click"] == {
            "label": "领取", "cost": 60, "portions": 1, "x": .516, "y": .648,
        }
        with pytest.raises(TaskError) as failure:
            await reward_panel.submit(game, "weekly", info, None, 103)
        assert failure.value.code == "weekly_allowance_changed"
    game.press.assert_awaited_once_with("f", settle=.4)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("verified", [True, False])
async def test_resume_inquisitor_requires_weekly_prompt_before_f(inquisitor_panel, tmp_path, verified):
    game, info, _ = inquisitor_panel
    game.ctx.artifact_dir = tmp_path
    receipt = {
        "target": {"target_name": "审判官", "category": "weekly"}, "entry": info,
        "entry_allowance": 0, "claim_submitted": False, "combat": {"cleared": True},
        "combat_only": True, "total_seconds": 130,
    }
    (tmp_path / "acceptance_probe_result.json").write_text(json.dumps(receipt), encoding="utf8")
    frame = game.frame.return_value
    frame.height, frame.width = 1080, 1920
    frame.pixels = np.zeros((100, 100, 3), np.uint8)
    icon = weekly_reward._exit_icon()
    frame.pixels[:icon.shape[0], :icon.shape[1]] = icon[:, :, None]
    if not verified:
        acceptance.record_approach.return_value = TextHit("领取任务", .99, .65, .54, .07, .03)
    resume = actions.weekly_recover_panel(game, {"target_name": "审判官"})
    if verified:
        result = await resume
        assert result["reward_dialog_verified"] and result["simulation"]["estimated_cost"] == 60
        assert result["browser_boundary_events"] == F_PRESS and not result["claim_submitted"]
        game.press.assert_awaited_once_with("f", settle=.4)
    else:
        with pytest.raises(TaskError) as failure:
            await resume
        assert failure.value.code == "reward_interaction_unverified"
        game.press.assert_not_awaited()
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("remaining", [0, 3])
async def test_explicit_weekly_match_rehearsal_enters_with_observed_allowance(setup, remaining):
    game, _, _ = setup
    acceptance.weekly.read_allowance.return_value = remaining
    result = await acceptance.probe(
        game, FarmTarget(category="weekly", target_name="墨菲克斯"),
        RoutineConfig(weekly={"mode": "matchmaking"}),
        rehearse=True, inspect_weekly_reward=True, combat_only=True,
    )
    entry = acceptance.weekly.enter_weekly.await_args
    assert entry.args[2] == remaining and entry.kwargs["settings"].mode == "matchmaking"
    assert result["combat"]["cleared"] and result["claim_submitted"] is False
    game.press.assert_not_awaited()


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


async def test_rehearsal_preserves_combat_scene_when_counter_is_unreadable(setup):
    game, _, calls = setup
    acceptance.combat.fight.side_effect = TaskError(
        "combat_result_unconfirmed", "计数不明", details={"combat": {"attack_clicks": 0}},
    )
    result = await acceptance.probe(
        game, FarmTarget(category="arc_exp", target_name="万花筒"), RoutineConfig(), rehearse=True,
    )
    assert result["combat_instance_retained"] and not result["reward_dialog_verified"]
    assert result["failure_code"] == "combat_result_unconfirmed"
    assert calls == ["acceptance_failed"]
    acceptance.farming.abandon_domain.assert_not_awaited()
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
    from cloud_nte.game.inspection.actions import reward_probe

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


@pytest.mark.parametrize("recovered", [True, False])
async def test_rehearsal_retries_lost_prompt_without_leaving_cleared_instance(
    setup, monkeypatch, recovered
):
    from cloud_nte.game.modules.stamina import reward_panel

    game, _, _ = setup
    prompt = TextHit("领取纪念品", .99, .7, .55, .1, .03)
    approach = AsyncMock(return_value=prompt)
    monkeypatch.setattr(acceptance, "record_approach", approach)
    original = acceptance.targets.open_reward_panel
    async def open_panel(*args, **kwargs):
        if not recovered or approach.await_count == 1:
            raise TaskError("reward_prompt_lost", "未能打开领奖框")
        return await original(*args, **kwargs)
    monkeypatch.setattr(acceptance.targets, "open_reward_panel", open_panel)
    monkeypatch.setattr(reward_panel, "inspect_panel", AsyncMock(return_value=reward_panel.RewardPanel(
        "硬币记", 1, (reward_panel.Offer("领取", 40, 1, .4, .65),), None,
    )))
    browser_events = [None, [], None, F_PRESS]
    game.browser.page = SimpleNamespace(evaluate=AsyncMock(
        side_effect=browser_events if recovered else [None, []] * 3,
    ))

    result = await acceptance.probe(
        game, FarmTarget(category="coins", target_name="硬币记"), RoutineConfig(), rehearse=True,
    )
    assert result["reward_dialog_verified"] is recovered
    assert not result["claim_submitted"]
    assert approach.await_count == (2 if recovered else 3)
    if recovered:
        assert result["browser_boundary_events"] == F_PRESS
        game.press.assert_awaited_once_with("f", settle=.4)
    else:
        assert result["cleared_instance_retained"]
        assert result["failure_code"] == "reward_prompt_lost"
        game.press.assert_not_awaited()
    game.click_text.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()
    acceptance.combat.fight.assert_awaited_once()


@pytest.mark.parametrize("arena_clear", [True, False])
async def test_unanswered_f_only_reapproaches_in_verified_cleared_arena(
    setup, monkeypatch, arena_clear,
):
    from cloud_nte.game.modules.stamina import reward_panel

    game, _, _ = setup
    prompt = TextHit("领取纪念品", .99, .7, .55, .1, .03)
    approach = AsyncMock(return_value=prompt)
    monkeypatch.setattr(acceptance, "record_approach", approach)
    panel = reward_panel.RewardPanel("合订本", 1, (reward_panel.Offer("领取", 40, 1, .4, .65),), None)
    monkeypatch.setattr(reward_panel, "inspect_panel", AsyncMock(side_effect=[
        TaskError("game_page_not_recognized", "未看到弹窗"), panel,
    ]))
    game.frame = AsyncMock()
    game.find = AsyncMock(side_effect=[None, None, prompt, prompt] if arena_clear else [prompt])
    game.checkpoint = AsyncMock()
    game.treasure_navigation_performance = {"waypoints": [{"keys": ["w"]}]}
    game.browser.input.hold = AsyncMock()
    game.browser.page = SimpleNamespace(evaluate=AsyncMock(side_effect=[
        None, F_PRESS, None, F_PRESS,
    ]))

    result = await acceptance.probe(game, FarmTarget(target_name="合订本"), RoutineConfig(), rehearse=True)
    assert result["reward_dialog_verified"] is arena_clear
    assert game.press.await_count == (2 if arena_clear else 1)
    assert approach.await_count == (2 if arena_clear else 1)
    if arena_clear:
        game.browser.input.hold.assert_awaited_once_with("s", .16)
    else:
        game.browser.input.hold.assert_not_awaited()
        assert result["cleared_instance_retained"]
    game.click_text.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()


async def test_reward_resume_opens_dialog_without_submit_or_exit(setup, monkeypatch):
    from cloud_nte.game.inspection.actions import reward_probe

    game, _, _ = setup
    prompt = TextHit("领取纪念品", .99, .7, .55, .1, .03)
    monkeypatch.setattr(acceptance, "record_approach", AsyncMock(return_value=prompt))
    game.browser.page = SimpleNamespace(evaluate=AsyncMock(side_effect=[None, F_PRESS]))
    result = await reward_probe(game, {"target": {"category": "character_exp", "target_name": "合订本"}})
    assert result["reward_dialog_verified"] and not result["claim_submitted"]
    game.press.assert_awaited_once_with("f", settle=0.4)
    game.click_text.assert_not_awaited()
    acceptance.farming.abandon_domain.assert_not_awaited()


async def test_rehearsal_with_positive_weekly_count_stops_before_entry_input(setup):
    game, _, _ = setup
    result = await acceptance.run(game, {
        "target": {"category": "weekly", "target_name": "贵腐巢母"},
    })
    assert result["last_safe_phase"] == "weekly_entry" and result["weekly_remaining"] == 3
    acceptance.weekly.open_entry.assert_awaited_once()
    acceptance.weekly.enter_weekly.assert_not_awaited()
    game.click_text.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_rehearsal_with_zero_weekly_count_stops_after_verified_clear(setup):
    game, _, _ = setup
    acceptance.weekly.read_allowance.return_value = 0
    result = await acceptance.run(game, {
        "target": {"category": "weekly", "target_name": "贵腐巢母"},
    })
    assert result["last_safe_phase"] == "combat_complete"
    assert result["weekly_remaining"] == 0 and not result["claim_submitted"]
    acceptance.weekly.boss_encounter.assert_awaited_once()
    acceptance.targets.approach_treasure.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_hunter_preserves_combat_when_dialog_approach_fails(setup, monkeypatch):
    from cloud_nte.game.modules.stamina import hunter_combat, hunter_rewards

    game, _, _ = setup
    hunter_probe = AsyncMock(return_value={"combat": {"cleared": True, "elapsed_seconds": 7}})
    monkeypatch.setattr(hunter_combat, "combat_probe", hunter_probe)
    monkeypatch.setattr(
        hunter_rewards,
        "inspect_reward",
        AsyncMock(side_effect=TaskError("hunter_reward_unreachable", "cannot approach")),
    )
    from cloud_nte.game.modules.stamina import hunter

    monkeypatch.setattr(hunter, "retreat", AsyncMock())
    with pytest.raises(TaskError) as error:
        await acceptance.probe(
            game, FarmTarget(category="hunter", target_name="音霸魔王"), RoutineConfig()
        )
    result = error.value.details["acceptance"]
    assert result["combat"]["cleared"] and result["combat_seconds"] == 7
    assert not result["claim_submitted"] and result["failed_phase"] == "reward_dialog"
    assert hunter_probe.await_args.kwargs["open_reward"] is False


async def test_hunter_entry_failure_does_not_count_as_combat(setup, monkeypatch):
    from cloud_nte.game.modules.stamina import hunter, hunter_combat

    game, clock, _ = setup

    async def miss_entry(*args, **kwargs):
        clock.now += 12
        raise TaskError("hunter_entry_timeout", "未确认无首铁驭交互")

    monkeypatch.setattr(hunter_combat, "combat_probe", miss_entry)
    monkeypatch.setattr(hunter, "retreat", AsyncMock())
    with pytest.raises(TaskError) as error:
        await acceptance.probe(game, FarmTarget(category="hunter", target_name="无首铁驭"),
                               RoutineConfig(), rehearse=True)

    result = error.value.details["acceptance"]
    assert result["failed_phase"] == "entry" and result["combat_seconds"] == 0
    assert "combat_started" not in result["phase_clock"] and result["returned_to_map"]


async def test_hunter_rehearsal_keeps_arena_on_reward_timeout(setup, monkeypatch):
    from cloud_nte.game.modules.stamina import hunter, hunter_combat, hunter_rewards

    game, _, _ = setup
    monkeypatch.setattr(hunter_combat, "combat_probe", AsyncMock(return_value={
        "combat": {"cleared": True}, "entry": {"hunter_arena_entered": True},
    }))
    monkeypatch.setattr(hunter_rewards, "approach_reward",
                        AsyncMock(side_effect=TaskError("hunter_reward_unreachable", "未到收容点")))
    leave, retreat = AsyncMock(), AsyncMock()
    monkeypatch.setattr(hunter_combat, "leave_hunter_arena", leave)
    monkeypatch.setattr(hunter, "retreat", retreat)
    result = await acceptance.probe(game, FarmTarget(category="hunter", target_name="无首铁驭"),
                                    RoutineConfig(), rehearse=True)
    assert result["cleared_instance_retained"] and not result["claim_submitted"]
    leave.assert_not_awaited()
    retreat.assert_not_awaited()
    game.press.assert_not_awaited()


@pytest.mark.parametrize("remaining", [0, 2])
@pytest.mark.parametrize("second", ["追踪", "传送", ""])
async def test_weekly_map_requires_two_tracking_only_frames(setup, second, remaining):
    from cloud_nte.game.modules.stamina.availability import can_skip

    game, _, _ = setup
    game.ctx.log = lambda _: None
    game.capture_evidence = AsyncMock(return_value="map.png")
    acceptance.weekly.read_allowance.return_value = remaining

    def panel(button):
        return [TextHit(text, .99, x, y, .07, .03) for text, x, y in [
            ("审判官", .83, .093), ("异象巡礼", .83, .15), ("收取奖励消耗", .79, .315), ("x60", .967, .315),
            ("本周领取奖励次数：", .79, .36), (f"{remaining}/3", .968, .36), (button, .86, .89)
        ]]

    async def goto(game, target):
        try:
            button = await acceptance.navigation.wait_teleport(game, target.target_name)
        except TaskError as exc:
            assert can_skip(exc)
            raise
        assert button.text == "传送"
        raise TaskError("teleport_available", "已找到传送")

    acceptance.navigation.goto_domain.side_effect = goto
    game.texts = AsyncMock(side_effect=[panel("追踪"), panel(second), panel("传送")])
    probe = acceptance.probe(game, FarmTarget(category="weekly", target_name="审判官"), RoutineConfig(),
                             rehearse=True, inspect_weekly_reward=True)
    if second == "追踪":
        result = await probe
        assert result["status"] == "skipped" and result["map_allowance"] == remaining
        assert result["last_safe_phase"] == "weekly_map" and result["map_action"] == "追踪"
        assert "手动通关" in result["message"]
        assert not result["claim_submitted"] and not result["reward_dialog_verified"]
    else:
        with pytest.raises(TaskError, match="已找到传送"):
            await probe
    acceptance.weekly.enter_weekly.assert_not_awaited()
    game.click_text.assert_not_awaited()
