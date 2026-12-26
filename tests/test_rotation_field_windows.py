"""Behavior regressions from the 302-second weekly acceptance's profile timings.

The recorded run switched 46 times for field_limit. These HUD sequences model
the observed team's ready/dark states; they do not claim to replay full combat.
"""

from dataclasses import replace

import pytest

from cloud_nte.game.combat.combat_hud import SkillReading
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.planning.combat_profiles import builtin_profiles
from cloud_nte.planning.routine import CombatConfig
from tests.test_automatic_combat import hud


def team(*, preferred_main_dps=None):
    planner = RotationPlanner(
        ("黑羽", "明音凛", "伊洛伊", "安魂曲"),
        CombatConfig(auto_dodge=False, preferred_main_dps=preferred_main_dps),
    )
    # Isolate sustained rotation after the initial party scan. Teammates have a
    # known available E, so reaching the hard limit has a worthwhile handoff.
    for state in planner.slots.values():
        state.last_seen = 90
        state.next_e = 0
    return planner


def act(planner, slot, now, *, e=False, q=False):
    decision = planner.decide(hud(slot=slot, e=e, q=q), now)
    planner.sent(decision, now)
    return decision


def test_support_can_finish_e_then_q_before_the_four_second_hard_limit():
    planner = team()
    assert act(planner, 3, 100, e=True, q=True).key == "e"
    assert planner.decide(hud(3, e=False, q=True), 100.7).kind == "wait"
    assert act(planner, 3, 100.81, q=True).key == "q"
    assert act(planner, 3, 103.4).kind == "attack"
    switch = act(planner, 3, 104, e=True)
    assert switch.kind == "switch" and switch.cause == "field_limit"
    assert planner.entered_at == 100


def test_main_damage_can_finish_q_then_e_and_attack_until_eight_seconds():
    planner = team(preferred_main_dps="安魂曲")
    assert planner.slots[4].profile.role == "main_dps"
    assert act(planner, 4, 100, e=True, q=True).key == "q"
    assert planner.decide(hud(4), 102.4).kind == "wait"
    assert act(planner, 4, 102.51, e=True).key == "e"
    assert act(planner, 4, 102.9).kind == "wait"
    assert act(planner, 4, 103.08).kind == "attack"
    assert act(planner, 4, 107.9).kind == "attack"
    switch = act(planner, 4, 108, e=True, q=True)
    assert switch.kind == "switch" and switch.cause == "field_limit"
    assert planner.entered_at == 100


def test_second_main_damage_hands_off_after_four_and_a_half_seconds_by_default():
    planner = team()
    assert planner.slots[2].profile.role == "main_dps"
    assert planner.slots[4].profile.role == "sub_dps"
    assert act(planner, 4, 100, e=True, q=True).key == "q"
    assert act(planner, 4, 102.51, e=True).key == "e"
    assert act(planner, 4, 104.49).kind == "attack"
    switch = act(planner, 4, 104.5, e=True, q=True)
    assert switch.kind == "switch" and switch.cause == "field_limit"


def test_sub_damage_uses_six_second_limit_without_resetting_on_ready_e():
    planner = team()
    for now, ready in [(100, True), (101, False), (102, True), (103, False), (105, True)]:
        decision = act(planner, 1, now, e=ready)
        assert decision.kind != "switch"
    switch = act(planner, 1, 106, e=True)
    assert switch.kind == "switch" and switch.cause == "field_limit"
    assert planner.entered_at == 100


def test_bounded_q_burst_defers_hard_limit_then_hands_off_before_another_e():
    planner = team()
    assert act(planner, 2, 100, e=True, q=True).key == "q"
    assert act(planner, 2, 101.6, e=True).key == "e"
    assert act(planner, 2, 108.1, e=True).key == "e"
    assert planner.slots[2].burst_until == 112
    assert act(planner, 2, 111).kind == "attack"
    switch = act(planner, 2, 112.1, e=True)
    assert switch.kind == "switch" and switch.cause == "field_limit"
    assert planner.entered_at == 100 and planner.slots[2].burst_until == 112


def test_unknown_character_keeps_four_second_limit_and_first_visit_scan():
    planner = RotationPlanner(("新角色甲", "新角色乙"), CombatConfig(auto_dodge=False))
    assert planner.slots[1].profile.field_seconds == 4
    act(planner, 1, 100)
    assert act(planner, 1, 103.9).kind == "attack"
    switch = planner.decide(hud(1, e=True), 104)
    assert switch.kind == "switch" and switch.slot == 2


def test_generic_character_gets_two_delivered_attacks_after_long_skill_animation():
    planner = RotationPlanner(("曳尔沐", "明音凛"), CombatConfig(auto_dodge=False))
    assert act(planner, 1, 100, e=True).kind == "skill"
    # No actionable frame until after the field limit.
    assert act(planner, 1, 109).kind == "attack"
    assert act(planner, 1, 109.2).kind == "attack"
    assert act(planner, 1, 109.4).cause == "field_limit"


@pytest.mark.parametrize("cooldown", [None, 0.0, 6.0])
def test_dark_q_counts_only_a_known_cooldown_and_never_an_energy_guess(cooldown):
    planner = RotationPlanner(("角色甲", "角色乙"), CombatConfig(auto_dodge=False))
    reading = replace(hud(1, e=False, q=False), ultimate=SkillReading(False, cooldown, 0))
    planner.decide(reading, 100)
    # Exclude E from the score so the test only asks whether Q became eligible.
    planner.slots[1].next_e = float("inf")
    assert planner.expected_skills(1, 105) == int(cooldown == 0)
    assert planner.expected_skills(1, 110) == int(cooldown is not None)
    assert planner.expected_skills(1, 1000) == int(cooldown is not None)


def test_never_observed_q_is_unknown_but_observed_ready_q_can_rank_a_teammate():
    planner = RotationPlanner(("角色甲", "角色乙"), CombatConfig(auto_dodge=False))
    planner.slots[1].next_e = float("inf")
    assert planner.expected_skills(1, 1000) == 0
    planner.decide(hud(1, e=False, q=True), 100)
    planner.slots[1].next_e = float("inf")
    assert planner.expected_skills(1, 101) == 1
    # A subsequent dark observation invalidates the earlier ready prediction.
    planner.decide(hud(1, e=False, q=False), 102)
    planner.slots[1].next_e = float("inf")
    assert planner.expected_skills(1, 1000) == 0


def test_submitted_q_cannot_reuse_its_precast_ready_state_after_leaving():
    planner = RotationPlanner(("角色甲", "角色乙"), CombatConfig(auto_dodge=False))
    decision = planner.decide(hud(1, e=False, q=True), 100)
    assert decision.key == "q"
    planner.sent(decision, 100)
    planner.slots[1].next_e = float("inf")
    # Even without a post-cast frame, expiring the anti-toggle lock cannot
    # assert that this spent ultimate has gained its energy back off-field.
    assert planner.expected_skills(1, 1000) == 0


def test_dark_off_field_q_cannot_make_an_unworthy_visited_teammate_worth_switching():
    planner = RotationPlanner(("角色甲", "角色乙"), CombatConfig(auto_dodge=False))
    planner.decide(hud(2, e=False, q=False), 100)
    planner.slots[2].next_e = 200
    planner.decide(hud(1, e=False, q=False), 101)
    choice = planner.decide(hud(1, e=False, q=False), 110)
    assert choice.kind == "attack"


def test_revised_builtin_pack_reports_its_version_and_hard_limits():
    planner = team()
    assert planner.profile_metadata["builtin_version"] == "2026.11.16.1"
    defaults = {p.character: p.field_seconds for p in builtin_profiles().profiles}
    assert [defaults[name] for name in planner.names] == [6, 8, 4, 8]
    assert [state.profile.field_seconds for state in planner.slots.values()] == [6, 8, 4, 4.5]



def test_stage_latency_tracker_computes_five_stage_ms_stats():
    from cloud_nte.game.common.latency import StageLatencyTracker

    tracker = StageLatencyTracker()
    tracker.record_cycle(
        t_frame=1.000,
        t_detect=1.010,
        t_decide=1.015,
        t_input_sent=1.020,
        frame_ms=12.0,
        expect_effect=True,
    )
    tracker.confirm_effect(1.060)
    tracker.record_cycle(
        t_frame=2.000,
        t_detect=2.020,
        t_decide=2.025,
        t_input_sent=2.035,
        frame_ms=18.0,
        expect_effect=False,
    )
    summary = tracker.summary()
    assert summary["frame_ms"]["p50"] == 15.0
    assert summary["detect_ms"]["p50"] == 15.0
    assert summary["decide_ms"]["p50"] == 5.0
    assert summary["input_ms"]["p50"] == 7.5
    assert summary["effect_ms"]["p50"] == 40.0
    assert summary["frame_ms"]["count"] == 2


def test_rotation_planner_respects_e_settle_even_after_cooldown_appears():
    planner = RotationPlanner(("角色甲", "角色乙"), CombatConfig(auto_dodge=False))
    choice = planner.decide(replace(hud(1, e=True), observed_at=100.0), 100.0)
    assert choice.kind == "skill" and choice.key == "e"
    planner.sent(choice, 100.0)
    assert planner.decide(replace(hud(1, e=False), observed_at=100.20), 100.20).kind == "wait"
    assert planner.decide(replace(hud(1, e=False), observed_at=100.40), 100.40).kind == "wait"
    resumed = planner.decide(replace(hud(1, e=False), observed_at=100.56), 100.56)
    assert resumed.kind == "attack"
