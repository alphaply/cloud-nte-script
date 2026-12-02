from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.overworld_v2.vision import gate_minimap_translation, moving_gate_position


def test_two_icons_calibrate_high_speed_zoom_in_manual_drive():
    mini = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2/gate_moving_minimap.png"))
    frame = np.zeros((226, 244, 3), np.uint8)
    frame[50:226, 68:244] = mini
    # Flag at (-33, +52), gate at (+12, -43), equivalent to about 177 px per map unit.
    assert moving_gate_position(frame) == pytest.approx((.459, 1.249), abs=.005)
    frame[50:226, 68:244] = cv2.flip(mini, 1)
    assert moving_gate_position(frame) is None


def test_registration_agrees_with_two_parked_world_map_positions():
    fixtures = Path(__file__).parent / "fixtures" / "overworld_v2"
    west, east = (cv2.imread(str(fixtures / f"gate_road_texture_{side}.png"), cv2.IMREAD_GRAYSCALE)
                  for side in ("west", "east"))
    # World maps read just before these two game frames at zero speed.
    delta = (.51113262 - .50145208, 1.03388190 - 1.01936108)
    assert gate_minimap_translation(west, east) == pytest.approx(delta, abs=1 / 230)
    assert gate_minimap_translation(east, west) == pytest.approx(tuple(-v for v in delta), abs=1 / 230)
    assert gate_minimap_translation(east, east) == (0., 0.)


def test_registration_rejects_static_hud_without_visible_road():
    blank = np.full((176, 176), 18, np.uint8)
    cv2.circle(blank, (88, 88), 72, 240, 2)
    cv2.circle(blank, (88, 88), 7, 220, -1)
    assert gate_minimap_translation(blank, blank) is None


def test_fence_and_shoulder_override_only_the_blocked_launch():
    from cloud_nte.game.modules.overworld_v2.vision import gate_post_correction

    fixtures = Path(__file__).parent / "fixtures" / "overworld_v2"
    outside_left = cv2.imread(str(fixtures / "gate_post_left.png"))
    centered = cv2.imread(str(fixtures / "gate_post_clear.png"))
    assert gate_post_correction(outside_left) == 1
    assert gate_post_correction(cv2.flip(outside_left, 1)) == -1
    assert gate_post_correction(centered) is None
    outside_left[94:262] = 0
    assert gate_post_correction(outside_left) is None


@pytest.mark.asyncio
async def test_map_fade_cannot_clear_the_left_gatepost_seen_twice_in_round_196(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import south_gate

    fixtures = Path(__file__).parent / "fixtures" / "overworld_v2"
    frames = [SimpleNamespace(pixels=cv2.imread(str(fixtures / f"gate_post_196_{name}.webp")))
              for name in ("map", "blocked", "stopped")]
    moving = cv2.resize(frames[1].pixels, (1920, 1080))
    moving[944:998, 900:1040] = cv2.imread(str(fixtures / "speed_003.png"))
    game = SimpleNamespace(frame=AsyncMock(side_effect=[
        frames[0], frames[1], SimpleNamespace(pixels=moving), frames[0], *frames[1:],
    ]))
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    # The last two frames were captured 0.73 s apart, both stopped on the tilted left shoulder.
    assert await south_gate._stopped_post_correction(game, (.51018, 1.01050), 3.945) == 1
    brake.assert_awaited_once_with(game, "Space")
    assert game.frame.await_count == 6


@pytest.mark.asyncio
async def test_gatepost_check_stops_when_the_world_map_never_closes(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import south_gate

    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / "gate_post_196_map.webp"
    game = SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=cv2.imread(str(fixture)))))
    abort = AsyncMock(side_effect=RuntimeError("unreadable"))
    monkeypatch.setattr(south_gate, "safe_abort", abort)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="unreadable"):
        await south_gate._stopped_post_correction(game, (.51018, 1.01050), 3.945)
    assert abort.await_args.args[1] == "overworld_v2_gate_pillar_view"
    assert all(reading == {"speed": "map"} for reading in abort.await_args.kwargs["state"]["readings"])


def test_registered_world_map_measures_only_the_straight_section_at_the_gate():
    from cloud_nte.game.modules.overworld_v2.vision import gate_map_road_centerline
    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / "gate_curve_world_map.png"
    frame = cv2.imread(str(fixture))
    curve = gate_map_road_centerline(frame)
    assert len(curve) == 4 and all(1.015 <= y <= 1.075 for _, y in curve)
    assert all(.510 < x < .525 for x, _ in curve)
    assert gate_map_road_centerline(np.zeros_like(frame)) is None


@pytest.mark.asyncio
async def test_final_map_zooms_until_the_camp_and_car_are_large_enough():
    import math
    from unittest.mock import Mock
    from cloud_nte.game.modules.overworld_v2.vehicle_control import _camp_map_view
    from cloud_nte.game.modules.overworld_v2.vision import south_gate_map_fix

    directory = Path(__file__).parent / "fixtures" / "overworld_v2"
    wide = np.zeros((1080, 1920, 3), np.uint8)
    wide[115:535, 744:1144] = cv2.imread(str(directory / "gate_map_wide_crop.png"))
    assert south_gate_map_fix(wide) and south_gate_map_fix(wide, min_width=700) is None
    large = np.zeros_like(wide)
    large[325:573, 390:1460] = cv2.imread(str(directory / "gate_map_large_crop.png"))
    position, yaw = south_gate_map_fix(large, min_width=700)
    wide_frame, large_frame = (SimpleNamespace(pixels=p) for p in (wide, large))
    game = SimpleNamespace(gate_map_phase="final", tap=AsyncMock(), drag=AsyncMock(), ctx=SimpleNamespace(log=Mock()),
                           frame=AsyncMock(side_effect=[wide_frame, wide_frame, large_frame]))
    result = await _camp_map_view(game, wide_frame)
    assert result == (position, math.degrees(yaw) % 360)
    assert game.last_parked_world_map[2] is large_frame
    assert [item.args for item in game.tap.await_args_list] == [(.05, .369), (.05, 364/1080), (.05, 364/1080)]


@pytest.mark.parametrize(("fixture", "measured"), [
    ("west", (.50145208, 1.01936108)), ("east", (.51113262, 1.03388190)),
])
def test_arrow_occlusion_does_not_snap_car_to_unseen_straight(fixture, measured):
    from cloud_nte.game.modules.overworld_v2.vision import gate_map_road_centerline, gate_minimap_straight_x
    directory = Path(__file__).parent / "fixtures" / "overworld_v2"
    curve = gate_map_road_centerline(cv2.imread(str(directory / "gate_curve_world_map.png")))
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[50:226, 68:244] = cv2.imread(str(directory / f"gate_road_texture_{fixture}.png"))
    assert gate_minimap_straight_x(pixels, (measured[0]+.010, measured[1]), curve) is None


def test_visible_straight_recovers_lateral_error_outside_arrow_overlay():
    from cloud_nte.game.modules.overworld_v2.vision import gate_minimap_straight_x
    curve = ((.520, 1.075), (.520, 1.055), (.520, 1.035), (.520, 1.015))
    pixels = np.full((1080, 1920, 3), 16, np.uint8)
    # The road is eight minimap pixels east of the arrow. A prior puts it
    # three more pixels to the east. Only the visible part below the arrow counts.
    pixels[138:166, 162:167] = 36
    actual = .520 - 8/230.
    assert gate_minimap_straight_x(pixels, (actual-3/230., .993), curve) == pytest.approx(actual, abs=.0045)
    pixels[:] = 16
    assert gate_minimap_straight_x(pixels, (actual, .993), curve) is None


def test_frozen_pylon_approach_recovers_before_passing_the_junction():
    from types import SimpleNamespace

    from cloud_nte.game.modules.overworld_v2.south_gate import _road_fix_frozen
    from cloud_nte.game.modules.overworld_v2.speed_control import SpeedSample

    game = SimpleNamespace()
    parked = (.19175, 1.55768)
    for at, measured, expected in ((0., parked, False), (.4, None, False), (.8, parked, True)):
        game.gate_speed_sample = SpeedSample(at, measured, 84., "20+", 44)
        assert _road_fix_frozen(game, parked, measured) is expected
    game.gate_speed_sample = SpeedSample(1., (.203, 1.556), 84., "20+", 44)
    assert not _road_fix_frozen(game, parked, (.203, 1.556))
    game.gate_speed_sample = SpeedSample(3., parked, 84., "zero", 0)
    assert not _road_fix_frozen(game, parked, parked)


@pytest.mark.parametrize(("position", "heading", "side"), [
    ((.2667698658, 1.5805891735), 257.3, "d"),
    ((.2404540764, 1.5893611033), 254.6, "d"),
    ((.4733872, 1.5249952), 83.8328, "a"),
])
def test_recorded_pickups_turn_toward_gate_axis(position, heading, side):
    from cloud_nte.game.modules.overworld_v2.departure import direct_gate_target, forward_steering
    from cloud_nte.game.modules.overworld_v2.routes import GATE, angle_diff_deg, bearing_deg
    target = direct_gate_target(position)
    assert target == (GATE[0], GATE[1] + .075)
    assert forward_steering(angle_diff_deg(bearing_deg(position, target), heading))[0] == side


def test_gate_axis_aim_remains_ahead_and_continuous_as_car_reaches_straight():
    from cloud_nte.game.modules.overworld_v2.departure import direct_gate_target
    from cloud_nte.game.modules.overworld_v2.routes import GATE
    depths = [.35, .16, .141, .140, .139, .080, .066, .065, .064, .020]
    for x in (.46, .56):
        targets = [direct_gate_target((x, GATE[1]+depth)) for depth in depths]
        assert all(px == GATE[0] and GATE[1] <= py < GATE[1]+depth for (px, py), depth in zip(targets, depths))
        assert all(0 <= p[1]-q[1] <= a-b+1e-10 for p, q, a, b in zip(targets, targets[1:], depths, depths[1:]))
