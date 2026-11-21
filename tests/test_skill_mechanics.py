from dataclasses import replace

from cloud_nte.game.combat.skill_mechanics import Choice, MechanicReading, SkillTakeover
from cloud_nte.planning.combat_profiles import SkillMechanic


def selection(**kwargs):
    return SkillTakeover(
        SkillMechanic(kind="selection", interface="verified-test", **kwargs), 1, 10
    )


def wheel(at, **kwargs):
    return MechanicReading(
        at,
        interface="verified-test",
        choices=(
            Choice("队友乙", 2, True, key="ArrowUp", auto_submit=True),
            Choice("队友丙", 3, True, key="ArrowRight", auto_submit=True),
            Choice("小贞", None, True, key="ArrowDown", auto_submit=True),
        ),
        **kwargs,
    )


def test_selection_prefers_configured_alive_teammate_and_confirms_close():
    p = selection(preferred_slots=[3, 2])
    assert p.decide(wheel(10), 10).kind == "release"
    assert p.decide(wheel(10.1), 10.1, (True, True, True)).key == "ArrowRight"
    assert p.decide(wheel(10.2, selected="队友丙"), 10.2).kind == "wait"
    assert p.decide(MechanicReading(10.3, normal=True), 10.3).kind == "wait"
    assert p.decide(MechanicReading(10.4, normal=True), 10.4).kind == "finish"


def test_unknown_and_down_teammates_fall_back_to_confirmed_available_companion():
    p = selection()
    p.decide(None, 10)
    assert p.decide(wheel(10.1), 10.1, (True, False, None)).key == "ArrowDown"


def test_unverified_bindings_never_guess_wasd_or_enter():
    p = selection()
    p.decide(None, 10)
    unknown = MechanicReading(10.1, "verified-test", choices=(Choice("小贞", available=True),))
    assert p.decide(unknown, 10.1).kind == "fail"


def test_selection_not_effective_retries_once_and_has_fixed_timeout():
    p = selection(timeout_seconds=4)
    p.decide(None, 10)
    assert p.decide(wheel(10.1), 10.1, (True, True, True)).kind == "key"
    assert p.decide(wheel(11.5), 11.5, (True, True, True)).kind == "key"
    assert p.decide(wheel(13), 13, (True, True, True)).kind == "wait"
    assert p.decide(wheel(14.1), 14.1).kind == "fail"
    assert p.selection_attempts == 2 and p.deadline == 14


def test_auto_release_requires_positive_feedback_not_absent_wheel():
    p = selection()
    p.decide(None, 10)
    assert p.decide(MechanicReading(10.1, normal=True), 10.1).kind == "wait"
    automatic = MechanicReading(10.2, normal=True, automatic=True, combo_feedback=True)
    assert p.decide(automatic, 10.2).kind == "wait"
    assert p.decide(replace(automatic, at=10.3), 10.3).kind == "finish"
    assert p.selection_attempts == 0


def test_overload_waits_for_each_combo_feedback_never_repeats_q_or_opens_wheel():
    p = SkillTakeover(SkillMechanic(kind="staged", interface="verified-test", max_stages=3), 1, 10)
    p.decide(None, 10)
    reading = MechanicReading(
        10.1,
        "verified-test",
        overload=True,
        completed_stages=0,
        followup_ready=True,
        followup_key="e",
    )
    for stage in range(3):
        now = 10.1 + stage
        assert p.decide(replace(reading, at=now, completed_stages=stage), now).key == "e"
        assert (
            p.decide(replace(reading, at=now + 0.1, completed_stages=stage), now + 0.1).kind
            == "wait"
        )
    assert p.decide(replace(reading, at=13.2, completed_stages=3), 13.2).kind == "wait"
    assert p.stage_inputs == 3
    assert p.decide(MechanicReading(14, normal=True), 14).kind == "wait"
    assert p.decide(MechanicReading(14.1, normal=True), 14.1).kind == "finish"


def test_failed_combo_unknown_interface_or_stale_frame_never_spams_input():
    p = SkillTakeover(SkillMechanic(kind="staged", interface="verified-test", max_stages=3), 1, 10)
    p.decide(None, 10)
    reading = MechanicReading(
        10.1, "verified-test", overload=True, followup_ready=True, followup_key="e"
    )
    assert p.decide(reading, 10.1).key == "e"
    assert p.decide(reading, 11).kind == "wait"
    assert p.decide(replace(reading, at=13.2), 13.2).kind == "fail"
    assert p.decide(replace(reading, at=13.3, interface="unknown"), 13.3).kind == "fail"


def test_emergency_uses_only_verified_cancel_once_then_confirms_normal_hud():
    p = selection()
    p.decide(None, 10)
    reading = replace(wheel(10.1), cancel_key="Escape")
    assert p.emergency(reading, 10.1).key == "Escape"
    assert p.emergency(reading, 10.2) is None
    assert p.decide(MechanicReading(10.3, normal=True), 10.3).kind == "wait"
    assert p.decide(MechanicReading(10.4, normal=True), 10.4).kind == "finish"
    assert selection().emergency(wheel(10), 10).kind == "fail"


def test_overload_exit_does_not_claim_unconfirmed_last_combo_succeeded():
    p = SkillTakeover(SkillMechanic(kind="staged", interface="verified-test", max_stages=3), 1, 10)
    p.decide(None, 10)
    r = MechanicReading(10.1, "verified-test", overload=True, followup_ready=True, followup_key="e")
    assert p.decide(r, 10.1).key == "e"
    assert p.decide(MechanicReading(10.5, normal=True), 10.5).kind == "wait"
    assert p.decide(MechanicReading(10.6, normal=True), 10.6).kind == "fail"
