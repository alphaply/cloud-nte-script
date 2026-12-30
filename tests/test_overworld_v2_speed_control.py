from pathlib import Path

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.overworld_v2.speed_control import (
    ImpactPause,
    LongitudinalMotion,
    SpeedSample,
    dashboard_kmh,
    road_action,
)
from cloud_nte.game.modules.overworld_v2.vision import _scene_template, stopped_police_meter


def test_tree_impact_releases_throttle_during_fall():
    pause = ImpactPause()
    assert not pause.coasting(0., 28, braking=False)
    assert not pause.coasting(.3, 20, braking=False)
    assert pause.coasting(.7, 9, braking=False)
    assert pause.coasting(1.8, None, braking=False)
    assert not pause.coasting(2., 0, braking=False)


def test_impact_uses_elapsed_time_across_missing_frames():
    pause = ImpactPause()
    assert not pause.coasting(0., 32, braking=False)
    assert not pause.coasting(.65, None, braking=False)
    assert pause.coasting(.99, 17, braking=False)
    assert pause.coasting(2.1, 9, braking=False)
    assert not pause.coasting(2.2, 9, braking=False)


def test_braking_and_old_readings_do_not_trigger_impact():
    pause = ImpactPause()
    assert not pause.coasting(0., 40, braking=False)
    assert not pause.coasting(.1, 31, braking=True)
    assert not pause.coasting(.5, 19, braking=False)
    assert not pause.coasting(1.6, 3, braking=False)


def test_two_lit_digits_remain_readable_over_a_sunlit_road():
    crop = Path(__file__).parent / "fixtures/overworld_v2/sunlit_018.png"
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[944:998, 900:1040] = cv2.imdecode(np.frombuffer(crop.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert dashboard_kmh(frame, "unknown") == 18
    assert dashboard_kmh(frame, "20+") is None
    frame[944:998, 964:997] = 0
    assert dashboard_kmh(frame, "unknown") is None


def test_stopped_meter_reads_three_zeros_over_the_west_road_flowers():
    crop = Path(__file__).parent / "fixtures/overworld_v2/west_row_zero_meter.png"
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[944:998,900:1040] = cv2.imdecode(np.frombuffer(crop.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert stopped_police_meter(frame)


@pytest.mark.parametrize("fixture", ["plate_over_zero_meter.png", "ridge_flowers_zero_meter.png"])
def test_obscured_digits_require_neutral_and_three_visible_zero_bases(fixture):
    crop = Path(__file__).parent / "fixtures/overworld_v2" / fixture
    frame = np.zeros((1080,1920,3), dtype=np.uint8)
    frame[940:1005,836:1040] = cv2.imdecode(np.frombuffer(crop.read_bytes(),np.uint8),cv2.IMREAD_COLOR)
    assert stopped_police_meter(frame)
    missing_digit = frame.copy()
    missing_digit[970:990,969:990] = 0
    assert not stopped_police_meter(missing_digit)
    frame[950:998,837:890] = 0
    assert not stopped_police_meter(frame)


def test_first_gear_stop_over_plate_needs_gear_and_three_unlit_zeroes():
    root = Path(__file__).parent / "fixtures/overworld_v2"
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[940:1005,836:1040] = load_template(root / "north_yard_first_gear_zero_meter.png")
    assert stopped_police_meter(frame)
    for left in (837, 909, 937, 965):
        partial = frame.copy()
        partial[950:998, left:left+27] = 0
        assert not stopped_police_meter(partial)
    for name in ("speed_003", "sunlit_018", "speed_203_046", "speed_203_049"):
        frame[944:998,900:1040] = load_template(root / f"{name}.png")
        assert not stopped_police_meter(frame)


@pytest.mark.parametrize("digits", [(7, 1), (2, 7), (1, 0, 6)])
def test_dashboard_distinguishes_exact_speeds_in_the_high_band(digits):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    glyphs = np.split(_scene_template("police_speed_unit_digits.png"), 10, axis=1)
    positions = [908, 936, 966][-len(digits):]
    for left, digit in zip(positions, digits):
        glyph = cv2.resize(glyphs[digit], (24, 36), interpolation=cv2.INTER_NEAREST) > 0
        frame[950:986, left:left + 24][glyph] = 255

    assert dashboard_kmh(frame, "20+") == int("".join(map(str, digits)))


def test_longitudinal_rate_uses_real_timestamps_and_ignores_untimed_or_parallel_displacement():
    motion = LongitudinalMotion()
    motion.observe(SpeedSample(10., (.521, 1.), 0., "10-19", 16))
    motion.observe(SpeedSample(10.25, (.521, .990), 0., "20+", 22))
    assert motion.rate == pytest.approx(.040)
    assert motion.braking_lead() == pytest.approx(.040 * (.15 + .25) + .040**2 / (2 * .08))

    motion.observe(SpeedSample(10.25, (.521, .80), 0., "20+", 72))
    assert motion.rate == pytest.approx(.040)
    motion.observe(SpeedSample(10.50, (.541, .990), 0., "20+", 72))
    assert motion.rate is None and motion.braking_lead() == 0.


def test_repeated_brake_distance_measurements_raise_lead_when_braking_was_weaker():
    motion = LongitudinalMotion()
    motion.observe(SpeedSample(1., (.521, 1.), 0., "20+", 27))
    motion.observe(SpeedSample(1.25, (.521, .990), 0., "20+", 29))
    bootstrap_lead = motion.braking_lead()
    motion.record("brake", 1.25, 1.70, (.521, .990), (.521, .975), start_rate=.040, end_rate=0.)
    motion.record("brake", 3., 3.60, (.521, .960), (.521, .944), start_rate=.040, end_rate=0.)

    assert motion.report()[0]["map_deceleration"] == pytest.approx(.040**2 / .030)
    assert motion.braking_lead() > bootstrap_lead
    assert motion.report()[1]["distance"] == .016


def test_missing_dashboard_read_uses_recent_speed_without_making_it_a_new_observation():
    motion = LongitudinalMotion()
    motion.observe(SpeedSample(1., (.52, 1.20), 0., "10-19", 16))
    missed = SpeedSample(1.50, (.52, 1.19), 0., "unknown")
    motion.observe(missed)

    assert motion.control_sample(missed) == SpeedSample(1.50, (.52, 1.19), 0., "10-19", 16)
    assert motion.sample == missed and motion.rate == pytest.approx(.02)
    late = SpeedSample(2.20, (.52, 1.17), 0., "unknown")
    assert motion.control_sample(late) == late


@pytest.mark.parametrize(("band", "kmh", "rate", "turn", "expected"), [
    ("20+", 22, .031, 0., "power"),
    ("20+", 27, .040, 0., "coast"),
    ("20+", 71, .060, 45., "brake"),
    ("20+", None, .061, 55., "brake"),
    ("20+", None, None, 0., "coast"),
])
def test_road_speed_uses_exact_speed_and_reliable_motion_for_overspeed(band, kmh, rate, turn, expected):
    assert road_action(SpeedSample(1., None, None, band, kmh), rate, turn, powered=True) == expected


def test_clear_approach_keeps_power_but_respects_turns_and_overspeed():
    sample = SpeedSample(1., (.54, 1.28), 10., "20+", 30)
    assert road_action(sample, .040, 16., powered=True, open_road=True) == "power"
    assert road_action(sample, .040, 36., powered=True, open_road=True) == "coast"
    assert road_action(sample, .080, 0., powered=True, open_road=True) == "brake"
