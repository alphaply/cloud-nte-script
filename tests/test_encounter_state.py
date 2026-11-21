from cloud_nte.game.combat.encounter_state import EncounterState


def active():
    state = EncounterState()
    assert not state.observe(True, 1, 0)
    assert state.observe(True, 2, 0.1)
    return state


def test_long_animation_and_second_health_bar_resume_the_same_encounter():
    state = active()
    assert not state.observe(False, 3, 1)
    # Empty health/bar disappearance is neither victory nor a ten-second failure.
    for now in (2, 5, 12, 25, 40):
        assert not state.observe(False, now + 3, now)
        assert not state.confirm_end(None, now + 3, now)
        assert not state.timed_out(now)
    assert not state.observe(True, 100, 41)
    assert state.observe(True, 101, 41.1)
    assert state.resumptions == 1 and state.evidence is None
    assert not state.report()["reward_verified"]


def test_reappearing_boss_invalidates_pending_success_and_requires_fresh_frames():
    state = active()
    state.observe(False, 3, 2)
    assert not state.confirm_end("challenge_success", 4, 3)
    assert not state.confirm_end("challenge_success", 4, 10)  # Same frozen frame.
    assert not state.observe(True, 5, 10.1)
    assert not state.confirm_end("challenge_success", 6, 10.2)
    assert state.observe(True, 7, 10.3)
    assert state.candidate is None and state.state == "active"


def test_repeated_success_confirms_combat_but_never_claims_reward():
    state = active()
    state.observe(False, 3, 1)
    assert not state.confirm_end("challenge_success", 4, 2)
    assert not state.confirm_end("challenge_success", 5, 2.1)
    assert state.confirm_end("challenge_success", 6, 2.5)
    assert state.state == "cleared" and state.evidence == "challenge_success"
    assert not state.report()["reward_verified"]


def test_no_signal_or_one_frame_flicker_cannot_extend_wait_forever():
    state = active()
    state.observe(False, 3, 1)
    assert not state.observe(True, 4, 44)
    assert not state.observe(False, 5, 44.1)
    assert not state.confirm_end(None, 6, 46)
    assert state.timed_out(46)
    assert state.evidence is None
