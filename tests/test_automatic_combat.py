import asyncio
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.combat import automatic_combat, combat_hud, continuous_combat
from cloud_nte.game.combat.audio_dodge import dodge_sample, matched_cue
from cloud_nte.game.combat.combat_hud import CombatHUD, SkillReading
from cloud_nte.game.combat.rotation import Decision, RotationPlanner
from cloud_nte.game.common import recovery
from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.modules.stamina import weekly
from cloud_nte.planning.routine import CombatConfig, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hud(slot=1, *, health=0.8, usable=(True, True, True, True), e=True, q=False):
    return CombatHUD(
        0,
        slot,
        int(health * 10000),
        10000,
        usable,
        SkillReading(e, None, 0.3 if e else 0),
        SkillReading(q, None, 0.3 if q else 0),
        (0, 0, 0, 0),
    )


def fixture_frame(label):
    cropped = load_template(Path(__file__).parent / "fixtures" / f"combat_hud_{label}.png")
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for i, y in enumerate(combat_hud.SLOT_Y):
        frame[y - 55 : y + 56, 1740:1851] = cropped[:111, i * 111 : (i + 1) * 111]
    for i, x in enumerate((1675, 1813)):
        frame[935:1001, x - 35 : x + 36] = cropped[111:, i * 71 : (i + 1) * 71]
    return frame


@pytest.mark.parametrize("slot", [1, 2, 3, 4])
@pytest.mark.parametrize("width", [1920, 1280])
def test_self_captured_hud_identifies_each_active_slot_at_both_viewports(slot, width):
    frame = fixture_frame(str(slot))
    frame = combat_hud.reference_frame(cv2.resize(frame, (width, width * 9 // 16)))
    selected, usable, _ = combat_hud.portrait_state(frame)
    assert selected == slot and all(usable)
    assert combat_hud.skill_reading(frame, [], 1675).ready
    assert combat_hud.skill_reading(frame, [], 1813).ready == (slot == 2)


def inquisitor_portraits(row):
    # Lossless lower arcs only: last HUD atlas, failure frame, clear, then the open world.
    strips = load_template(Path(__file__).parent / "fixtures" / "combat_hud_inquisitor.webp")
    return np.split(np.split(strips, 4)[row], 4, axis=1)


@pytest.mark.parametrize("row", [0, 1], ids=["last_tiles", "failure_frame"])
def test_inquisitor_red_scenery_does_not_replace_the_active_crescent(row):
    crops = inquisitor_portraits(row)
    selected, usable, scores = combat_hud.portrait_tiles(crops)
    assert selected == 2 and all(usable)
    assert scores[1] - scores[3] >= 0.08
    # If a skill covers slot 2, the red backdrop behind slot 4 is not a fallback.
    crops[1][:] = 0
    assert combat_hud.portrait_tiles(crops)[0] is None


@pytest.mark.parametrize("row", [2, 3], ids=["clear", "open_world"])
def test_short_red_hp_arc_is_not_an_active_crescent(row):
    selected, usable, _ = combat_hud.portrait_tiles(inquisitor_portraits(row))
    assert selected == 4 and usable[1] is False


def test_local_pink_flash_and_tied_crescents_do_not_confirm_a_switch():
    crops = inquisitor_portraits(0)
    crops[3][:] = (170, 40, 230)
    assert combat_hud.portrait_tiles(crops)[0] == 2
    crops[3] = crops[1].copy()
    assert combat_hud.portrait_tiles(crops)[0] is None


def test_ultimate_tint_preserves_the_active_crescent():
    strip = load_template(Path(__file__).parent / "fixtures" / "combat_hud_tinted.png")
    assert combat_hud.portrait_tiles(np.split(strip, 4, axis=1))[0] == 4


def test_missing_arcs_detect_depleted_party_but_blank_frame_has_no_active_role():
    selected, usable, _ = combat_hud.portrait_state(fixture_frame("depleted"))
    assert selected == 4 and usable[:2] == (False, False) and usable[2] is not True
    assert combat_hud.portrait_state(np.zeros((1080, 1920, 3), np.uint8))[0] is None


def test_depletion_needs_distinct_frames_of_the_same_teammate():
    watch = continuous_combat.DepletionWatch()
    for i in range(12):
        usable = (False, True, True, True) if i % 2 == 0 else (True, False, True, True)
        assert watch.update(i, hud(usable=usable), (1, 2, 3, 4), i * 0.2) == []
    # Unknown health resets a suspect; repeated reads of one frame add no evidence.
    assert watch.update(12, hud(usable=(True, None, True, True)), (1, 2, 3, 4), 2.4) == []
    dead = hud(usable=(True, False, True, True))
    assert watch.update(13, dead, (1, 2, 3, 4), 3) == []
    assert watch.update(13, dead, (1, 2, 3, 4), 4) == []
    assert watch.update(14, dead, (1, 2, 3, 4), 4.1) == []
    assert watch.update(15, dead, (1, 2, 3, 4), 4.2) == [2]


def test_visible_cooldown_overrides_white_icon_and_ambiguous_health_is_rejected():
    frame = fixture_frame("2")
    hits = [TextHit("12.5", 0.99, 1675 / 1920, 0.9, 0.02, 0.02)]
    value = combat_hud.skill_reading(frame, hits, 1675)
    assert not value.ready and value.cooldown == 12.5
    health = TextHit("8000/10000", 0.99, 0.5, 0.94, 0.1, 0.03)
    assert combat_hud.parse_health([health]) == (8000, 10000)
    assert combat_hud.parse_health([health, health]) == (None, None)
    assert combat_hud.parse_health([replace(health, score=0.7)]) == (None, None)


def test_legacy_actions_remain_manual_and_explicit_auto_wins():
    assert CombatConfig().mode == "automatic"
    assert CombatConfig.model_validate({"actions": [{"key": "e"}]}).mode == "sequence"
    assert (
        CombatConfig.model_validate({"mode": "automatic", "actions": [{"key": "e"}]}).mode
        == "automatic"
    )


def test_opening_uses_active_character_without_a_profile_priority_switch():
    planner = RotationPlanner(
        ("黑羽", "明音凛", "伊洛伊", "安魂曲"), CombatConfig(auto_dodge=False)
    )
    decision = planner.decide(hud(), 100)
    assert decision.kind == "skill" and decision.slot == 1
    assert planner.pending_switch is None


def test_low_health_switches_before_skills_and_never_to_depleted_slot():
    planner = RotationPlanner(("黑羽", "明音凛", "伊洛伊", "安魂曲"), CombatConfig())
    decision = planner.decide(hud(1, health=0.2, usable=(True, False, True, True)), 100)
    assert decision.kind == "switch" and decision.slot in (3, 4)
    planner.sent(decision, 100)
    for now in (103, 106):
        retry = planner.decide(hud(), now)
        assert retry.kind == "switch" and retry.slot == decision.slot
        planner.sent(retry, now)
        assert planner.decide(hud(), now + 1).kind == "attack"
    assert planner.decide(hud(), 109).cause == "switch_deferred"


def test_delayed_switch_confirmation_ends_retries_before_target_skill():
    planner = RotationPlanner(("黑羽", "明音凛", "伊洛伊", "安魂曲"), CombatConfig())
    switch = planner.decide(hud(health=.2, usable=(True, False, True, False)), 100)
    assert switch.kind == "switch" and switch.slot == 3
    planner.sent(switch, 100)
    retry = planner.decide(hud(), 103)
    assert retry.kind == "switch" and retry.slot == 3
    planner.sent(retry, 103)
    after = planner.decide(hud(slot=3), 103.3)
    assert after.kind == "skill" and after.slot == 3
    assert planner.pending_switch is None and planner.switch_retries == 0


def test_survivor_switch_skips_fallen_and_dark_slots_then_wraps_after_decline():
    planner = RotationPlanner(("甲", "乙", "丙", "丁"), CombatConfig())
    planner.decide(hud(slot=2), 100)
    dead = replace(hud(slot=2, health=0), switch_ready=(True, False, False, True))
    switch = planner.decide(dead, 101)
    assert (switch.cause, switch.slot) == ("survivor", 4)
    planner.sent(switch, 101)
    assert planner.decide(dead, 101.2).kind == "wait"
    planner.decline_revive()
    after = planner.decide(replace(dead, switch_ready=(True,) * 4), 102)
    assert (after.cause, after.slot) == ("survivor", 1)
    planner.sent(after, 102)
    assert planner.decide(hud(slot=1), 102.5).kind == "skill"
    assert planner.pending_switch is None
    full = replace(hud(slot=1), cycle_full=True, reaction_ready=(False, True, False, True))
    assert not planner.reaction_partners(full)
    assert planner.decide(hud(slot=1, health=0.1), 104).slot == 3


def test_declined_substitute_does_not_disable_the_last_survivor():
    planner = RotationPlanner(("甲", "乙"), CombatConfig())
    planner.decide(hud(), 100)
    planner.sent(Decision("switch", "2", "换人", 2), 101)
    planner.decline_revive()
    assert planner.decide(hud(), 102).kind == "skill"
    assert planner.slots[1].health > 0 and planner.slots[2].health == 0
    assert planner.decide(hud(health=0), 103).kind == "party_down"


def test_transform_ultimate_is_not_toggled_off_and_skill_is_not_repeated_blindly():
    planner = RotationPlanner(("黑羽",), CombatConfig(auto_dodge=False))
    reading = hud(q=True)
    e = planner.decide(reading, 100)
    assert e.key == "e"
    planner.sent(e, 100)
    q = planner.decide(reading, 100.8)
    assert q.key == "q"
    planner.sent(q, 100.8)
    assert planner.decide(reading, 101.6).kind == "wait"
    enhanced = planner.decide(reading, 104)
    assert enhanced.key == "e"
    planner.sent(enhanced, 104)
    assert planner.decide(reading, 105).kind == "attack"


def test_damage_alone_does_not_trigger_audio_dodge():
    planner = RotationPlanner(("未知角色",), CombatConfig(dodge_interval_seconds=10))
    planner.decide(hud(), 100)
    planner.sent(Decision("dodge", "a", "test"), 100)
    decision = planner.decide(hud(health=0.7), 101.1)
    assert decision.kind != "dodge"
    planner.config.auto_dodge = False
    assert planner.decide(hud(health=0.6), 102.2).kind == "skill"


async def test_cancel_during_auto_attack_releases_mouse_and_outer_all_inputs(monkeypatch):
    mouse = SimpleNamespace(down=AsyncMock(), up=AsyncMock())
    control = SimpleNamespace(release=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=control, page=SimpleNamespace(mouse=mouse, evaluate=AsyncMock(return_value=dict(locked=True, target='gamePlayLayer')))),
        ctx=SimpleNamespace(combat_party=("测试",), log=Mock()),
        checkpoint=AsyncMock(),
    )
    observer = fake_observer()
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)
    monkeypatch.setattr(
        automatic_combat,
        "asyncio",
        SimpleNamespace(sleep=AsyncMock(side_effect=asyncio.CancelledError)),
    )
    with pytest.raises(asyncio.CancelledError):
        await automatic_combat.fight(
            game,
            CombatConfig(auto_dodge=False),
            evidence_prefix="test",
            progress_reader=AsyncMock(return_value=(0, 1)),
            advance=False,
        )
    mouse.down.assert_awaited_once()
    mouse.up.assert_awaited_once()
    control.release.assert_awaited_once()
    observer.close.assert_awaited_once()


def fake_observer(*, fresh=True, **changes):
    now = time.monotonic()
    tiles = SimpleNamespace(captured_at=now, frame_id=1, source="video_tiles")

    def check():
        if fresh:
            tiles.captured_at = time.monotonic()
            tiles.frame_id += 1

    values = dict(
        start=AsyncMock(),
        close=AsyncMock(),
        check=Mock(side_effect=check),
        outcome=None,
        latest=tiles,
        hud=hud(e=False),
        gate=True,
        frames=1,
        first_at=now,
        last_at=now,
        progress=(0, 1),
        latencies=[10],
        recognition_ms=[1],
        ocr_calls=1,
    )
    return SimpleNamespace(**(values | changes))


async def test_unknown_slot_and_hp_pause_inputs_and_share_the_same_timeout(monkeypatch):
    observer = fake_observer(fresh=False, hud=hud(slot=None))
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("甲",), emit=Mock(), log=Mock(),
                            diagnostics={"dodge_receipt": True}),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    send = AsyncMock()
    times = iter((6, 12, 12.1))
    start = observer.latest.captured_at

    async def next_frame(_):
        elapsed = next(times)
        observer.latest.captured_at = start + elapsed
        observer.latest.frame_id += 1
        observer.hud = replace(hud(slot=None if elapsed == 6 else 1), hp=None)

    clock = SimpleNamespace(monotonic=lambda: observer.latest.captured_at)
    monkeypatch.setattr(continuous_combat, "time", clock)
    monkeypatch.setattr(continuous_combat, "asyncio", SimpleNamespace(sleep=next_frame))
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    with pytest.raises(TaskError, match="血条不明") as failure:
        await continuous_combat.fight(
            game, CombatConfig(auto_dodge=False), evidence_prefix="unknown", observer=observer,
            progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
        )
    assert failure.value.code == "combat_hud_unreadable"
    phases = failure.value.details["combat"]["performance"]["diagnostics"]["phases_ms"]
    assert {"missing_slot", "missing_slot_and_health", "missing_health"} <= phases.keys()
    game.ctx.log.assert_any_call("当前槽位不明，暂停排轴")
    game.ctx.log.assert_any_call("血条不明，暂停排轴")
    assert observer.latest.captured_at == start + 12.1
    send.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()


@pytest.mark.parametrize("result", ["flash", "survivor", "trackless_defeat", "combat_party_down"])
async def test_recheck_042112_zero_bar_before_switch_or_party_down(monkeypatch, result):
    # Station 10 upper lane, 04:21:12. No HP digits, zero fill, slot 1 switch still lit.
    start = 2510.812855472
    first = replace(
        hud(slot=2, usable=(False, None, False, False), e=False),
        observed_at=start, hp=None, hp_max=None, health_fraction=0,
        active_scores=(0, 0.1813, 0, 0), switch_ready=(True, False, False, False),
        skill=SkillReading(False, None, 0.0004), reaction_ready=(None, False, None, None),
        cycle_full=False, elements=("红", "紫", "蓝", "红"),
    )
    observer = fake_observer(fresh=False, hud=first)
    observer.latest.captured_at = start
    planner = RotationPlanner(("甲", "乙", "丙", "丁"), CombatConfig(auto_dodge=False))
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=planner.names, emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )
    elapsed = iter((0.1, 0.3, 0.6, 1.1, 1.3))

    async def next_frame(_):
        at = start + next(elapsed)
        observer.latest.captured_at = at
        observer.latest.frame_id += 1
        if result == "flash":
            observer.hud = replace(hud(1), observed_at=at)
        elif result == "survivor":
            observer.hud = replace(first, observed_at=at, party_usable=(True, False, False, False))
        elif result == "trackless_defeat":
            observer.check.side_effect = TaskError("trackless_defeat", "本行未通关")
        else:
            observer.hud = replace(first, observed_at=at, switch_ready=(False,) * 4)

    async def send(_, decision):
        assert observer.latest.captured_at > start
        assert decision.slot == 1
        assert (result, decision.kind) in {("flash", "skill"), ("survivor", "switch")}
        observer.outcome = "cleared"

    clock = SimpleNamespace(monotonic=lambda: observer.latest.captured_at)
    monkeypatch.setattr(continuous_combat, "time", clock)
    monkeypatch.setattr(continuous_combat, "asyncio", SimpleNamespace(sleep=next_frame))
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    run = continuous_combat.fight(
        game, planner.config, evidence_prefix="recheck", observer=observer, planner=planner,
        progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
    )
    if result in {"flash", "survivor"}:
        assert (await run)["cleared"]
        if result == "flash":
            assert not planner.switch_blocked_until and planner.slots[2].health > 0
    else:
        with pytest.raises(TaskError) as failure:
            await run
        assert failure.value.code == result
        if result == "combat_party_down":
            assert observer.latest.captured_at - start >= 1
    game.browser.input.release.assert_awaited_once()


async def test_victory_keeps_last_unconfirmed_skill_in_the_totals(monkeypatch):
    observer = fake_observer(hud=hud(e=True))
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)

    async def send(game, decision):
        assert decision.kind == "skill"
        observer.outcome = "cleared"

    monkeypatch.setattr(automatic_combat, "execute_input", send)
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )
    result = await continuous_combat.fight(
        game,
        CombatConfig(auto_dodge=False),
        evidence_prefix="test",
        progress_reader=AsyncMock(return_value=(0, 1)),
        advance=False,
    )
    assert result["cleared"] and result["skill_inputs"] == 1
    assert result["cooldown_transitions"] == 0 and result["unconfirmed_skill_inputs"] == 1


async def test_complete_counter_without_victory_sends_no_auto_inputs(monkeypatch):
    observer = fake_observer(
        gate=False,
        progress=(1, 1),
        check=Mock(side_effect=TaskError("combat_result_unconfirmed", "未确认胜利")),
    )
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)
    send = AsyncMock()
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    control = SimpleNamespace(release=AsyncMock())
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=control),
        find=AsyncMock(return_value=None),
    )
    with pytest.raises(TaskError) as failure:
        await automatic_combat.fight(
            game,
            CombatConfig(),
            evidence_prefix="test",
            progress_reader=AsyncMock(return_value=(1, 1)),
            advance=False,
        )
    assert failure.value.code == "combat_result_unconfirmed"
    send.assert_not_awaited()
    control.release.assert_awaited_once()


@pytest.mark.parametrize("old_frame,gate", [(True, True), (False, False)])
async def test_stale_frame_or_missing_combat_anchor_pauses_inputs(monkeypatch, old_frame, gate):
    observer = fake_observer(gate=gate, fresh=not old_frame)
    if old_frame:
        observer.latest.captured_at -= 1
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)
    monkeypatch.setattr(
        continuous_combat,
        "asyncio",
        SimpleNamespace(sleep=AsyncMock(side_effect=asyncio.CancelledError)),
    )
    send = AsyncMock()
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    with pytest.raises(asyncio.CancelledError):
        await continuous_combat.fight(
            game,
            CombatConfig(auto_dodge=False),
            evidence_prefix="test",
            progress_reader=AsyncMock(return_value=(0, 1)),
            advance=False,
        )
    send.assert_not_awaited()
    observer.close.assert_awaited_once()


def test_periodic_dodge_cannot_starve_attacks_when_observation_is_slow():
    planner = RotationPlanner(("未知角色",), CombatConfig())
    reading = hud(e=False)
    kinds = []
    for now in range(100, 130, 3):
        decision = planner.decide(reading, now)
        kinds.append(decision.kind)
        planner.sent(decision, now)
    assert kinds.count("attack") >= 7
    assert kinds.count("dodge") <= 3


async def test_weekly_retry_waits_for_teleport_recovery_and_rechecks_allowance(monkeypatch):
    from cloud_nte.game.combat import automatic_combat as auto

    monkeypatch.setattr(auto, "prepare", AsyncMock())
    enter = AsyncMock()
    monkeypatch.setattr(weekly, "enter_weekly", enter)
    monkeypatch.setattr(
        weekly,
        "boss_encounter",
        AsyncMock(side_effect=[TaskError("combat_party_down", "down"), {"cleared": True}]),
    )
    restore = AsyncMock(return_value={"method": "teleport"})
    monkeypatch.setattr(recovery, "revive_party", restore)
    allowance = AsyncMock(return_value=2)
    monkeypatch.setattr(weekly, "read_allowance", allowance)
    game = SimpleNamespace(ensure_map=AsyncMock())
    with pytest.raises(TaskError) as failure:
        await weekly.enter_and_fight_weekly(game, {"target_name": "贵腐巢母"}, RoutineConfig(), 3)
    assert failure.value.code == "weekly_allowance_changed"
    enter.assert_awaited_once()
    restore.assert_awaited_once()


async def test_last_defeat_still_recovers_party_without_reentering(monkeypatch):
    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock())
    enter = AsyncMock()
    monkeypatch.setattr(weekly, "enter_weekly", enter)
    monkeypatch.setattr(
        weekly, "boss_encounter", AsyncMock(side_effect=TaskError("combat_defeat", "down"))
    )
    restore = AsyncMock(return_value={"method": "teleport"})
    monkeypatch.setattr(recovery, "revive_party", restore)
    with pytest.raises(TaskError) as failure:
        await weekly.enter_and_fight_weekly(
            SimpleNamespace(),
            {"target_name": "贵腐巢母"},
            RoutineConfig(combat={"max_retries": 0}),
            3,
        )
    assert failure.value.details["recoveries"] == [{"method": "teleport"}]
    enter.assert_awaited_once()
    restore.assert_awaited_once()


@pytest.mark.parametrize("restored_ok", [True, False])
async def test_teleport_must_show_two_usable_party_frames(monkeypatch, restored_ok):
    from cloud_nte.game.common import navigation
    from cloud_nte.game.modules.city import city
    from cloud_nte.game.modules.stamina import farming
    from cloud_nte.planning.routine import FarmTarget

    info = {"target_name": "贵腐巢母", "stamina": 100, "reward_cost": 60}
    monkeypatch.setattr(farming, "abandon_domain", AsyncMock())
    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock())
    tower = AsyncMock()
    monkeypatch.setattr(city, "teleport_owner_tower", tower)
    teleport = AsyncMock(return_value={**info, "stamina": 101})
    monkeypatch.setattr(navigation, "goto_domain", teleport)
    readings = AsyncMock(return_value=hud(usable=(True, True, True, restored_ok)))
    monkeypatch.setattr(combat_hud, "observe", readings)
    tick = iter(range(100, 1000))
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: next(tick)))
    monkeypatch.setattr(recovery, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(combat_party=("甲", "乙", "丙", "丁"), log=Mock(), emit=Mock()),
        capture_evidence=AsyncMock(),
    )
    call = recovery.revive_party(game, FarmTarget(category="weekly", target_name="贵腐巢母"), info)
    if restored_ok:
        assert (await call)["method"] == "teleport"
        assert readings.await_count == 2 and info["stamina"] == 101
    else:
        with pytest.raises(TaskError) as failure:
            await call
        assert failure.value.code == "combat_recovery_unconfirmed"
        game.ctx.emit.assert_not_called()
    tower.assert_awaited_once()
    if restored_ok:
        teleport.assert_awaited_once()
    else:
        teleport.assert_not_awaited()


async def test_recovery_disabled_does_not_teleport_or_blindly_retry(monkeypatch):
    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock())
    enter = AsyncMock()
    monkeypatch.setattr(weekly, "enter_weekly", enter)
    monkeypatch.setattr(
        weekly, "boss_encounter", AsyncMock(side_effect=TaskError("combat_defeat", "down"))
    )
    restore = AsyncMock()
    monkeypatch.setattr(recovery, "revive_party", restore)
    with pytest.raises(TaskError):
        await weekly.enter_and_fight_weekly(
            SimpleNamespace(),
            {"target_name": "贵腐巢母"},
            RoutineConfig(combat={"revive_by_teleport": False}),
            3,
        )
    restore.assert_not_awaited()
    enter.assert_awaited_once()


def test_party_names_reject_ambiguous_slot_without_changing_the_team():
    hits = [
        TextHit(name, 0.99, x, 0.7, 0.1, 0.02)
        for name, x in [("黑羽", 0.2), ("明音凛", 0.4), ("伊洛伊", 0.6), ("安魂曲", 0.8)]
    ]
    assert automatic_combat.party_names(hits) == ("黑羽", "明音凛", "伊洛伊", "安魂曲")
    with pytest.raises(TaskError, match="编队"):
        automatic_combat.party_names(hits + [TextHit("另一角色", 0.99, 0.2, 0.7, 0.1, 0.02)], strict_party_read=True)


@pytest.mark.parametrize("protagonist", ["Ethan", "Ethan01", "主角Ethan"])
def test_party_names_accept_custom_protagonist_name_without_reading_levels(protagonist):
    hits = [
        TextHit(name, 0.99, x, 0.7, 0.1, 0.02)
        for name, x in [("翳", 0.2), ("薄荷", 0.4), (protagonist, 0.6), ("早雾", 0.8)]
    ]
    hits += [
        TextHit(label, 0.99, x, 0.65, 0.1, 0.02)
        for label, x in [("Lv.50", 0.2), ("Lv60", 0.4), ("LV·80", 0.6), ("04", 0.8)]
    ]
    assert automatic_combat.party_names(hits) == ("翳", "薄荷", protagonist, "早雾")
    with pytest.raises(TaskError, match="编队"):
        automatic_combat.party_names(hits + [TextHit("OtherPlayer", 0.99, 0.6, 0.7, 0.1, 0.02)], strict_party_read=True)


async def test_guide_waits_for_delayed_frame_after_scroll_without_extra_scrolling(monkeypatch):
    from cloud_nte.game.common import navigation
    from cloud_nte.planning.routine import FarmTarget

    ordinary = TextHit("墨菲克斯", 0.99, 0.45, 0.315, 0.1, 0.03)
    target = TextHit("贵腐巢母", 0.99, 0.45, 0.746, 0.1, 0.03)
    first = [TextHit("前往", 0.99, 0.91, 0.283, 0.03, 0.03)]
    last = first + [TextHit("前往", 0.99, 0.91, 0.714, 0.03, 0.03)]
    game = SimpleNamespace(
        click_text=AsyncMock(),
        find=AsyncMock(return_value=None),
        scroll=AsyncMock(),
        tap=AsyncMock(),
        texts=AsyncMock(
            side_effect=[[ordinary], first, [ordinary], first, [ordinary, target], last]
        ),
    )
    monkeypatch.setattr(navigation, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    assert (
        await navigation.select_guide_target(
            game, FarmTarget(category="weekly", target_name="贵腐巢母")
        )
        == "贵腐巢母"
    )
    assert game.scroll.await_count == 2  # Initial reset, then only one forward scroll.
    game.click_text.assert_awaited_once_with("异象巡礼", navigation.GUIDE_DOMAIN_TABS)
    game.tap.assert_awaited_once_with(0.91, 0.714, settle=1.5)


@pytest.mark.parametrize("kind", ["dodge", "counter"])
async def test_observing_audio_counts_cues_and_keeps_attacking(monkeypatch, kind):
    monkeypatch.setenv("CLOUD_NTE_AUDIO_OBSERVE", "1")
    sampled = asyncio.Event()
    observer = fake_observer(start=sampled.wait)
    sample = dodge_sample(kind).ravel()
    windows = (sample[i:i+3200] for i in range(0, len(sample)-3199, 400))
    pcm = next(window for window in windows if matched_cue(window) == kind)

    async def evaluate(_):
        sampled.set()
        return {"status": "reading", "id": "a", "clock": 1, "pcm": pcm}

    async def send(game, decision):
        assert game.audio_interrupt is None
        assert decision.kind == "attack"
        observer.outcome = "cleared"

    monkeypatch.setattr(automatic_combat, "execute_input", send)
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=Mock(), log=Mock()),
        browser=SimpleNamespace(page=SimpleNamespace(evaluate=evaluate),
                                input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )
    async with asyncio.timeout(2):
        result = await continuous_combat.fight(
            game, CombatConfig(auto_dodge=False), observer=observer, evidence_prefix="observe",
            progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
        )
    assert result["performance"]["audio"]["cue_hits"][kind] == 1
    assert result["attack_clicks"] == 1
    assert result["dodges"] == result["audio_counters"] == result["expired_audio_cues"] == 0


async def test_audio_counter_prioritizes_e_skill_then_dodge_then_attack(monkeypatch):
    dispatched = []
    observer = fake_observer(hud=hud(e=False))
    observer.check = Mock()
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)

    async def fake_execute(game, decision):
        dispatched.append((decision.kind, decision.key, decision.cause))

    monkeypatch.setattr(automatic_combat, "execute_input", fake_execute)

    class ScriptedAudio:
        def __init__(self):
            self.interrupt = asyncio.Event()
            self.windows = self.non_silent = self.hits = 0
            self.audio_path = "web_audio_output"
            self.status = "active"
            self.cue_hits = {"dodge": 0, "counter": 0}
            self.detected_at = 0.0
            self.kind = None

        async def listen(self, game, on_dodge=None, *, on_cue=None):
            # 1) Counter with E ready -> casts E skill
            observer.hud = hud(e=True)
            await on_cue("counter", time.monotonic(), 0.25, {"dodge": 0.0, "counter": 0.25})
            # 2) Counter with E not ready -> falls back to dodge
            observer.hud = hud(e=False)
            await on_cue("counter", time.monotonic(), 0.24, {"dodge": 0.0, "counter": 0.24})
            # 3) Immediate counter while both E and dodge cooldown active -> falls back to attack
            await on_cue("counter", time.monotonic(), 0.23, {"dodge": 0.0, "counter": 0.23})
            observer.outcome = "cleared"
            await asyncio.Event().wait()

    monkeypatch.setattr(continuous_combat, "AudioDodge", ScriptedAudio)
    monkeypatch.setattr(continuous_combat, "close_reader", AsyncMock())
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )
    result = await continuous_combat.fight(
        game,
        CombatConfig(auto_dodge=True),
        evidence_prefix="counter_prio",
        progress_reader=AsyncMock(return_value=(0, 1)),
        advance=False,
    )
    assert [row for row in dispatched if row[2].startswith("audio_")] == [
        ("skill", "e", "audio_counter"),
        ("dodge", "d", "audio_counter_dodge"),
        ("counter", "attack", "audio_counter_attack"),
    ]
    assert result["audio_counters"] == 3
    assert result["skill_inputs"] == 1
    assert result["dodges"] == 1


async def test_audio_dodge_allows_moderate_frame_age_and_sets_planner_settle(monkeypatch):
    dispatched = []
    emitted = []
    now = time.monotonic()
    tiles = SimpleNamespace(captured_at=now - 1.3, frame_id=1, source="video_tiles")
    observer = fake_observer(fresh=False, latest=tiles, hud=hud(e=False))
    observer.check = Mock()
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)
    monkeypatch.setattr(automatic_combat, "execute_input", AsyncMock(side_effect=lambda _g, d: dispatched.append(d)))

    planner = RotationPlanner(("测试",), CombatConfig(auto_dodge=True))

    class ScriptedAudio:
        def __init__(self):
            self.interrupt = asyncio.Event()
            self.windows = self.non_silent = self.hits = 0
            self.audio_path = "media_stream"
            self.status = "active"
            self.cue_hits = {"dodge": 0, "counter": 0}
            self.detected_at = 0.0
            self.kind = None

        async def listen(self, game, on_dodge=None, *, on_cue=None):
            # 1.3s frame age must NOT suppress life-saving dodge; >2.5s DOES suppress.
            await on_cue("dodge", time.monotonic(), 0.22, {"dodge": 0.22, "counter": 0.0})
            # An expired cue is dropped even if the frame itself is recent enough.
            await on_cue("dodge", time.monotonic() - 0.3, 0.22, {"dodge": 0.22, "counter": 0.0})
            tiles.captured_at = time.monotonic() - 3.0
            await on_cue("dodge", time.monotonic(), 0.22, {"dodge": 0.22, "counter": 0.0})
            observer.outcome = "cleared"
            await asyncio.Event().wait()

    monkeypatch.setattr(continuous_combat, "AudioDodge", ScriptedAudio)
    monkeypatch.setattr(continuous_combat, "close_reader", AsyncMock())
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=emitted.append, log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )
    result = await continuous_combat.fight(
        game,
        CombatConfig(auto_dodge=True),
        evidence_prefix="dodge_settle",
        progress_reader=AsyncMock(return_value=(0, 1)),
        advance=False,
        planner=planner,
    )
    assert len(dispatched) == 1 and dispatched[0].kind == "dodge"
    assert result["expired_audio_cues"] == 1
    assert planner.settle_until > time.monotonic() - 1.0
    suppressed = [e for e in emitted if e.get("details", {}).get("kind") == "audio_dodge_suppressed"]
    assert len(suppressed) == 1 and "已过期" in suppressed[0]["message"]

async def test_stalled_domain_counter_reacquires_enemy(monkeypatch):
    from cloud_nte.game.combat import combat
    from cloud_nte.game.common import targets

    observer = fake_observer(progress=(5, 6))
    now = time.monotonic()
    monkeypatch.setattr(continuous_combat, "time", SimpleNamespace(monotonic=lambda: now))
    observer.check.side_effect = lambda: setattr(observer.latest, "captured_at", now)
    monkeypatch.setattr(combat, "encounter_progress", AsyncMock(return_value=(5, 6)))

    async def send(game, decision):
        nonlocal now
        now += 21

    async def search(game, *, still_active):
        assert still_active()
        observer.outcome = "cleared"
        assert not still_active()
        return True

    monkeypatch.setattr(targets, "engage_visible_enemy", search)
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("测试",), emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())), capture_evidence=AsyncMock(),
    )
    result = await continuous_combat.fight(
        game, CombatConfig(auto_dodge=False), observer=observer, evidence_prefix="test",
    )
    assert result["cleared"] and result["target_searches"] == 1


@pytest.mark.parametrize("names", [None, (), ("黑羽",), ("黑羽", "", "明音凛", "新伙伴")])
async def test_missing_names_preserve_combat_loop_and_receipt(names, monkeypatch):
    observer = fake_observer(hud=replace(hud(slot=2), elements=("红", "蓝", "紫", "白")))
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=names, emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )

    async def send(game, decision):
        assert decision.kind == "skill" and decision.slot == 2
        observer.outcome = "cleared"

    monkeypatch.setattr(automatic_combat, "execute_input", send)
    options = dict(evidence_prefix="test", progress_reader=AsyncMock(return_value=(0, 1)),
                   advance=False, observer=observer)
    if not names or not all(names):
        with pytest.raises(TaskError, match="编队"):
            await continuous_combat.fight(game, CombatConfig(), strict_party_read=True, **options)
    result = await continuous_combat.fight(game, CombatConfig(auto_dodge=False), **options)
    assert result["cleared"] and result["skill_inputs"] == 1
    slots = result["profiles"]["resolved_profiles"]
    assert slots[1]["character"] == "未知槽位2" and slots[1]["source"] == "generic"
    if names and len(names) == 1:
        assert slots[0]["source"] == "builtin" and slots[3]["character"] == "未知槽位4"
    elif names:
        assert slots[0]["source"] == slots[2]["source"] == "builtin"
        assert result["protagonist_suggestion"] == "新伙伴"
    else:
        assert all(s["source"] == "generic" for s in slots)
        assert "protagonist_suggestion" not in result
    game.browser.input.release.assert_awaited_once()


def test_party_name_holes_and_ambiguous_names_do_not_shift_slots():
    hits = [TextHit(name, .95, x, .7, .1, .02) for x, name in
            ((.2, "甲"), (.2, "乙"), (.6, "黑羽"), (.8, "甲"))]
    assert automatic_combat.party_names(hits) == ("未知槽位1", "未知槽位2", "黑羽", "甲")
    assert automatic_combat.party_names([]) == tuple(f"未知槽位{i}" for i in range(1, 5))
    with pytest.raises(TaskError):
        automatic_combat.party_names([], strict_party_read=True)


async def test_heavy_attack_uses_registered_interruptible_input(monkeypatch):
    attack = AsyncMock()
    monkeypatch.setattr(automatic_combat, "basic_attack", attack)
    game = SimpleNamespace(browser=SimpleNamespace(input=Mock()))
    await automatic_combat.execute_input(game, Decision("heavy_attack", "attack", "蓄力", 1, .85))
    attack.assert_awaited_once_with(game, .85, asyncio.sleep, ignore_interrupt=False)


async def test_fight_uses_cached_party_alias_and_nickname(client, settings, monkeypatch):
    from tests.test_catalog_schema import CHARACTER
    from tests.test_remote_catalog import SETTINGS, mock_http, snapshot

    protagonist = {**CHARACTER, "id": "zero", "character": "零", "is_protagonist": True,
                   "aliases": [], "ocr_fixes": [], "role": "main_dps"}
    ally = {**CHARACTER, "q_hold_seconds": .41, "skill_order": ["q", "e"]}
    mock_http(monkeypatch, snapshot(profiles=[protagonist, ally]))
    assert client.post(SETTINGS + "/sync").json()["ok"]
    ctx = SimpleNamespace(combat_party=("未耒角色", "本机昵称", "未知槽位3", "黑羽"), emit=Mock(),
                          log=Mock(), protagonist_name="本机昵称",
                          remote_catalog=settings.data_dir / "remote-catalog")
    game = SimpleNamespace(ctx=ctx, browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
                           capture_evidence=AsyncMock())
    observer = fake_observer(hud=hud(e=True, q=True))

    async def send(game, decision):
        assert decision.key == "q" and decision.hold_seconds == .41
        observer.outcome = "cleared"

    monkeypatch.setattr(automatic_combat, "execute_input", send)
    result = await continuous_combat.fight(
        game, CombatConfig(auto_dodge=False), evidence_prefix="test", observer=observer,
        progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
    )
    slots = result["profiles"]["resolved_profiles"]
    assert [s["source"] for s in slots] == ["remote", "remote", "generic", "builtin"]
    assert slots[0]["character"] == "未来角色" and slots[1]["character"] == "零"
    assert "protagonist_suggestion" not in result
