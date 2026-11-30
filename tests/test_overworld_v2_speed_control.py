import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.overworld_v2.speed_control import (
    LongitudinalMotion,
    SpeedSample,
    dashboard_kmh,
    road_action,
)
from cloud_nte.game.modules.overworld_v2.vision import _scene_template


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


@pytest.mark.parametrize(("band", "kmh", "rate", "turn", "expected"), [
    ("20+", 22, .031, 0., "power"),
    ("20+", 27, .040, 0., "coast"),
    ("20+", 71, .060, 45., "brake"),
    ("20+", None, .061, 55., "brake"),
    ("20+", None, None, 0., "coast"),
])
def test_road_speed_uses_exact_speed_and_reliable_motion_for_overspeed(band, kmh, rate, turn, expected):
    assert road_action(SpeedSample(1., None, None, band, kmh), rate, turn, powered=True) == expected
