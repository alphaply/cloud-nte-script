from dataclasses import replace

import pytest

from cloud_nte.game.combat.rotation import RotationPlanner, reaction_neighbors
from cloud_nte.game.modules.overworld.overworld_combat import FieldRotation
from cloud_nte.planning.routine import CombatConfig
from tests.test_automatic_combat import hud


def scene(
    at,
    *,
    slot=1,
    e=False,
    candidates=(False, True, False, False),
    usable=(True, True, True, True),
    full=True,
):
    return replace(
        hud(slot, e=e, q=False, usable=usable),
        observed_at=at,
        cycle_full=full,
        reaction_ready=candidates,
    )


def planner(names=("角色甲", "角色乙")):
    return RotationPlanner(names, CombatConfig(auto_dodge=False))


def test_full_cycle_allows_only_one_finishing_e_and_never_renews_deadline():
    p = planner()
    first = p.decide(scene(10, e=True), 10)
    assert first.cause == "reaction_finish"
    p.sent(first, 10)
    deadline = p.reaction_handoff.deadline
    assert p.decide(scene(10, e=True), 10.4).kind == "wait"  # old frame
    assert p.decide(scene(10.5, e=True), 10.5).kind == "wait"
    second = p.decide(scene(10.56, e=True), 10.56)
    assert second.kind == "switch" and second.cause == "reaction"
    assert p.reaction_handoff.deadline == deadline and p.reaction_handoff.e_sent


def test_e_not_ready_does_not_wait_for_it_or_use_a_newly_ready_e():
    p = planner()
    assert p.decide(scene(10), 10).kind == "wait"  # new-frame validation only
    assert p.decide(scene(10.1, e=True), 10.1).kind == "switch"


def test_switch_key_dimming_during_transition_preserves_avatar_confirmation():
    p = planner()
    p.decide(scene(10), 10)
    action = p.decide(scene(10.1), 10.1)
    p.sent(action, 10.1)
    transition = replace(scene(10.2), switch_ready=(False, False, False, False))
    assert p.decide(transition, 10.2).kind == "wait"
    assert p.pending_switch == 2
    p.decide(scene(10.4, slot=2, candidates=(False, False, False, False)), 10.4)
    assert p.active == 2 and p.pending_switch is None and p.reaction_latched


def test_deadline_runs_from_request_while_current_action_finishes():
    p = planner()
    p.settle_until = 10.9
    assert p.decide(scene(10, e=True), 10).kind == "wait"
    assert p.reaction_handoff.deadline == 10.8
    assert p.decide(scene(10.95, e=True), 10.95).kind == "switch"


def test_flashing_candidates_rank_expected_cooldowns_before_character_priority():
    p = planner(("角色甲", "角色乙", "角色丙"))
    p.slots[2].profile.priority = 99
    p.slots[2].next_e = p.slots[2].next_q = 20
    both = (False, True, True, False)
    p.decide(scene(10, candidates=both), 10)
    selected = p.decide(scene(10.1, candidates=both), 10.1)
    assert selected.kind == "switch" and selected.slot == 3


def test_flash_target_becomes_unavailable_returns_to_attacking_instead_of_waiting():
    p = planner()
    p.decide(scene(10), 10)
    choice = p.decide(scene(10.1, usable=(True, False, None, None)), 10.1)
    assert choice.kind == "attack" and p.reaction_handoff is None


def test_current_highlight_without_full_cycle_and_candidate_does_not_request_reaction():
    for frame in (scene(10, full=False), scene(10, candidates=(True, False, False, False))):
        p = planner()
        assert p.decide(frame, 10).kind == "attack"
        assert p.reaction_handoff is None


def test_short_cooldown_e_cannot_starve_longest_field_handoff():
    p = planner()
    for at, ready in [
        (10, True),
        (10.8, False),
        (11, True),
        (11.8, False),
        (12, True),
        (13, False),
    ]:
        action = p.decide(scene(at, e=ready, full=False), at)
        p.sent(action, at)
    action = p.decide(scene(14.1, e=True, full=False), 14.1)
    assert action.cause == "field_limit" and action.slot == 2
    assert p.entered_at == 10


def test_no_worthy_alive_candidate_keeps_current_attacking_after_limit():
    p = planner()
    p.decide(scene(10, full=False), 10)
    p.slots[2].last_seen = 11
    p.slots[2].next_e = p.slots[2].next_q = 30
    assert p.decide(scene(15, full=False), 15).kind == "attack"
    assert p.decide(scene(16, full=False, usable=(True, None, None, None)), 16).kind == "attack"


def test_reaction_switch_needs_avatar_confirmation_and_no_ping_pong_on_same_full_ring():
    p = planner()
    p.decide(scene(10), 10)
    switch = p.decide(scene(10.1), 10.1)
    p.sent(switch, 10.1)
    assert p.decide(scene(10.2, e=True), 10.2).kind == "wait"
    next_role = p.decide(scene(10.3, slot=2, e=True, candidates=(True, False, False, False)), 10.3)
    assert next_role.kind == "skill" and p.pending_switch is None
    assert p.reaction_latched and p.reaction_handoff is None
    p.sent(next_role, 10.3)
    assert (
        p.decide(scene(11.5, slot=2, candidates=(True, False, False, False)), 11.5).kind == "attack"
    )
    assert p.reaction_handoff is None
    p.decide(scene(11.6, slot=2, full=False), 11.6)
    p.decide(scene(12, slot=2, candidates=(True, False, False, False)), 12)
    assert p.reaction_handoff is not None


def test_invalid_target_is_not_retried_after_switch_input():
    p = planner()
    p.decide(scene(10), 10)
    p.sent(p.decide(scene(10.1), 10.1), 10.1)
    after = p.decide(scene(13, usable=(True, False, None, None)), 13)
    assert after.kind == "attack" and p.pending_switch is None


def test_blinking_candidate_does_not_reset_finishing_window_or_allow_second_e():
    p = planner()
    finish = p.decide(scene(10, e=True), 10)
    p.sent(finish, 10)
    p.decide(scene(10.5, candidates=(False,) * 4), 10.5)
    after = p.decide(scene(10.9, e=True), 10.9)
    assert after.kind == "switch"
    assert p.reaction_handoff.deadline == 10.8 and p.reaction_handoff.e_sent


def test_temporary_switch_lock_keeps_current_attacking_without_new_teammate_skills():
    p = planner()
    for at in (10, 11):
        p.sent(p.decide(scene(at, full=False), at), at)
    switch = p.decide(scene(15, full=False), 15)
    assert switch.kind == "switch"
    p.sent(switch, 15)
    pending = p.decide(scene(15.5, e=True, full=False), 15.5)
    assert pending.kind == "attack" and pending.slot == 1
    for at in (18, 21):
        retry = p.decide(scene(at, full=False), at)
        assert retry.kind == "switch"
        p.sent(retry, at)
    assert p.decide(scene(24, full=False), 24).cause == "switch_deferred"
    assert p.decide(scene(25, e=True, full=False), 25).kind == "skill"
    assert p.decide(scene(26, full=False), 26).kind != "switch"
    assert p.decide(scene(30, full=False), 30).kind == "switch"

@pytest.mark.parametrize("planner_type", [RotationPlanner, FieldRotation])
def test_known_partners_share_confirmed_handoffs_without_badges_or_profiles(planner_type):
    p = planner_type(("新甲", "新乙", "新丙", "新丁"), CombatConfig(auto_dodge=False))
    def observe(t, slot, full=True):
        reading = scene(t, slot=slot, candidates=(False, False, False, False), full=full)
        return p.decide(replace(reading, elements=("蓝", "黄", "红", "白")), t)

    observe(10, 2)
    first = observe(10.1, 2)
    assert first.slot == 1 and first.cause == "reaction"
    p.sent(first, 10.1)
    observe(10.2, 2)
    assert p.handoffs == {}
    observe(10.4, 1)
    assert p.handoffs == {(2, 1): 1}
    observe(12, 2, False)
    observe(14, 2)
    second = observe(14.1, 2)
    assert second.slot == 4 and second.cause == "reaction"
    p.sent(second, 14.1)
    observe(14.3, 3)
    assert p.handoffs == {(2, 1): 1}


def test_element_plan_tracks_slot_order_unknowns_and_ring_wrap():
    assert reaction_neighbors(("黄", "绿", "白", None), 3) == (1, 2)
    assert reaction_neighbors(("绿", None, "白", "白"), 1) == (3, 4)
    assert reaction_neighbors(("白", "红", None), 3) == ()


def test_field_rotation_keeps_known_neighbors_when_the_hud_loses_colors():
    p = FieldRotation(("甲", "乙", "丙", "丁"), CombatConfig(auto_dodge=False))
    for i, expected in enumerate(("attack", "attack", "jump_attack")):
        now = 10 + i
        colors = ("黄", "红", "蓝", "紫") if i == 0 else (None,) * 4
        choice = p.decide(replace(scene(now, full=False), elements=colors), now)
        assert choice.kind == expected
        p.sent(choice, now)
    choice = p.decide(replace(scene(13, full=False), elements=(None,) * 4), 13)
    assert choice.kind == "switch" and choice.slot == 3


@pytest.mark.parametrize("planner_type", [RotationPlanner, FieldRotation])
def test_unknown_pair_uses_badge_but_known_incompatible_badge_is_ignored(planner_type):
    p = planner_type(("甲", "乙", "丙", "丁"), CombatConfig(auto_dodge=False))
    reading = replace(scene(10, slot=2, candidates=(True, False, True, True)),
                      elements=("红", "黄", None, "蓝"), switch_ready=(True, True, True, False))
    p.decide(reading, 10)
    choice = p.decide(replace(reading, observed_at=10.1), 10.1)
    assert choice.cause == "reaction" and choice.slot == 3
