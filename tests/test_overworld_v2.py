from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, call

import numpy as np
import pytest

from cloud_nte.game.common.results import StepResult
from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules import overworld_v2
from cloud_nte.game.modules.overworld_v2 import (
    departure,
    driving,
    routes,
    south_gate,
    vehicle_control,
    vision,
    workflow,
)
from cloud_nte.runtime.browser import TaskError


def _blank_frame(width: int = 1920, height: int = 1080) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def test_central_south_handoff_follows_the_painted_lane_before_the_fence():
    from cloud_nte.game.modules.overworld_v2.camp_drive import driving_target

    south, inside = routes.build_demo_route()[11:13]
    points = south.points + inside.points[1:4]
    assert south.end == inside.start
    for i in (10, 11, 12):
        assert abs(routes.angle_diff_deg(routes.bearing_deg(points[i-1], points[i]), 0.)) < 12
    approach = (.446, .786)
    aim = routes.bearing_deg(approach, driving_target(approach, points, 10, .033))
    assert 0 < aim < 24


def test_first_slot_can_be_verified_from_all_three_bench_shortcuts():
    from pathlib import Path


    frame = load_template(Path(__file__).parent / "fixtures/overworld/dismounted_party_hud.webp")
    assert vision.read_party_vitality(frame).active_slot == 1
    frame[500:528, 1860:1887] = 0
    assert vision.read_party_vitality(frame).active_slot is None


def test_dim_digit_of_active_second_member_does_not_force_slot_one(monkeypatch):
    from pathlib import Path

    frame = load_template(Path(__file__).parent / "fixtures/overworld/dismounted_party_hud.webp")
    frame[365:395,1860:1887] //= 3
    monkeypatch.setattr(vision, "portrait_state", lambda _: (2, (True,)*4, (0., .45, 0., 0.)))
    assert vision.read_party_vitality(frame).active_slot == 2


@pytest.mark.parametrize("slot", [1, 2, 3, 4])
def test_bench_shortcuts_identify_each_field_slot_despite_an_ambiguous_portrait(monkeypatch, slot):
    from pathlib import Path


    fixtures = Path(__file__).parent / "fixtures"
    frame = load_template(fixtures / "overworld/dismounted_party_hud.webp")
    phone = load_template(fixtures / "overworld_v2/phone_bench_shortcuts.png")
    for index, (y, cut) in enumerate(zip(vision.SLOT_Y, np.vsplit(phone, 4)), 1):
        area = frame[y-13:y+15, 1860:1887]
        if slot == 2 or (index != 2 and index != slot):
            area[:] = cut
        elif index == slot:
            area[:] = cut // 2
    monkeypatch.setattr(vision, "portrait_state", lambda _: (1, (True,)*4, (0.,)*4))
    assert vision.read_party_vitality(frame).active_slot == slot


def test_canhong_stealth_ready_in_sunlight_and_on_cooldown():
    from pathlib import Path


    pair = load_template(Path(__file__).parent / "fixtures/overworld_v2/canhong_stealth_hud.png")
    frame = _blank_frame()
    for crop, expected in zip(np.vsplit(pair, 2), (True, False)):
        frame[969:1016, 1536:1601] = crop
        assert vision.stealth_ready(frame) == expected


def _round_200_damage_frame(name):
    from pathlib import Path

    import cv2
    # Only the wanted indicator moves and scales in the new HUD.
    fixture = load_template(
        Path(__file__).parent / "fixtures/overworld_v2" / f"damage_200_{name}.png"
    )
    frame = _blank_frame()
    frame[153:327, 118:314] = cv2.resize(fixture[:160, :180], (196, 174))
    frame[652:752, 930:1040] = fixture[:100, 180:]
    return SimpleNamespace(pixels=frame)


def test_sunlit_north_slope_dashboard_still_reports_zero():
    from pathlib import Path


    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / "north_slope_zero_meter.png"
    frame = _blank_frame()
    frame[944:998, 900:1040] = load_template(fixture)

    assert vision.cruiser_speed_band(frame) == "zero"


@pytest.mark.asyncio
@pytest.mark.parametrize(("digits", "initial_band"), [("046", "unknown"), ("049", "20+")])
async def test_round203_reads_moving_driver_even_when_the_dashboard_unit_is_obscured(digits, initial_band):
    from pathlib import Path


    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / f"speed_203_{digits}.png"
    pixels = _blank_frame()
    pixels[944:998, 900:1040] = load_template(fixture)
    assert vision.cruiser_speed_band(pixels) == initial_band
    game = _make_fake_game(pixels)
    _, _, seated = await south_gate._read_gate_pose(game, (.23387, 1.690), use_drive_help=True, motion_only=True)
    assert seated and game.gate_speed_sample.kmh == int(digits)
    assert game.gate_speed_band == "20+"
    game.texts.assert_not_awaited()


@pytest.mark.parametrize(("sample", "offset"), [
    ("round92_south_gate_before", None),
    ("round92_south_gate_overlap", None),
    ("round92_south_gate_after", 7),
    ("round93_south_gate_after", 6),
])
def test_gate_marker_recovers_as_it_emerges_behind_the_arrow(sample, offset):
    from pathlib import Path

    import cv2

    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / f"{sample}.png"
    frame = _blank_frame()
    frame[169:203, 149:192] = cv2.resize(load_template(fixture), (43, 34))
    pose = vision.south_gate_marker_below_arrow(frame)
    if offset is None:
        assert pose is None
    else:
        assert pose == pytest.approx((routes.GATE[0], routes.GATE[1] - offset / 230))


def _draw_party_portraits(frame: np.ndarray, *, alive_slots: tuple[bool, bool, bool, bool], active_slot: int | None = 1):
    """Paint synthetic portrait arcs matching `combat_hud.portrait_state` geometry."""
    slot_y = (247, 380, 513, 646)
    yy, xx = np.mgrid[:111, :111]
    dist = np.hypot(xx - 55, yy - 55)
    active_ring = (dist > 27) & (dist < 43) & (yy > 69) & (xx < 83)
    health_arc = (dist > 40) & (dist < 48) & (yy > 55) & (xx < 65)
    for idx, is_alive in enumerate(alive_slots):
        cy = slot_y[idx]
        tile = frame[cy - 55 : cy + 56, 1740:1851]
        if is_alive:
            tile[health_arc] = (235, 235, 235)  # white HP arc
        if active_slot == idx + 1:
            tile[active_ring] = (170, 40, 230)  # magenta/pink active crescent
    if active_slot is not None and any(alive_slots):
        # Active bottom HP bar at pixels[1003:1030, 805:1120]
        frame[1012:1022, 815:1100] = (240, 240, 240)


def _make_fake_input():
    held_log: list[tuple[str, float]] = []
    key_downs: list[str] = []
    key_ups: list[str] = []
    moves: list[tuple[float, float]] = []
    releases: list[int] = []

    async def key_down(key: str):
        key_downs.append(key)

    async def key_up(key: str):
        key_ups.append(key)

    async def hold(key: str, seconds: float):
        held_log.append((key, seconds))

    async def move_relative(dx: float, dy: float):
        moves.append((dx, dy))

    async def release():
        releases.append(1)

    ctl = SimpleNamespace(
        key_down=AsyncMock(side_effect=key_down),
        key_up=AsyncMock(side_effect=key_up),
        hold=AsyncMock(side_effect=hold),
        move_relative=AsyncMock(side_effect=move_relative),
        release=AsyncMock(side_effect=release),
        held_log=held_log,
        key_downs=key_downs,
        key_ups=key_ups,
        moves=moves,
        releases=releases,
    )
    return ctl


def _make_fake_game(pixels: np.ndarray | None = None):
    img = pixels if pixels is not None else _blank_frame()
    persisted: list[tuple[str, str, dict]] = []

    async def persist_state(kind, key, value):
        persisted.append((kind, key, value))

    ctx = SimpleNamespace(
        expected_uid="uid_test",
        account_state={},
        persist_state=persist_state,
        persisted=persisted,
        log=lambda _msg: None,
    )
    ctl = _make_fake_input()
    frame_obj = SimpleNamespace(pixels=img, width=1920, height=1080, data=b"png")
    game = SimpleNamespace(
        ctx=ctx,
        browser=SimpleNamespace(input=ctl),
        current=frame_obj,
        frame=AsyncMock(return_value=frame_obj),
        texts=AsyncMock(return_value=[]),
        find=AsyncMock(return_value=None),
        wait_text=AsyncMock(return_value=TextHit("ok", 0.99, 0.5, 0.5, 0.05, 0.05)),
        click_text=AsyncMock(return_value=TextHit("ok", 0.99, 0.5, 0.5, 0.05, 0.05)),
        tap=AsyncMock(),
        press=AsyncMock(),
        scroll=AsyncMock(),
        drag=AsyncMock(),
        phone=AsyncMock(),
        dismiss_reward=AsyncMock(return_value=False),
        wait_map=AsyncMock(),
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(return_value="evidence.png"),
    )
    return game


# ---------------------------------------------------------------------------
# 1. Routes & geometry tests
# ---------------------------------------------------------------------------


def test_route_continuity_and_terrain_tags():
    main_legs = routes.build_route(include_northwest=False)
    assert len(main_legs) == 13
    assert main_legs[0].from_name == "南门"
    assert main_legs[0].start == routes.GATE
    assert main_legs[-1].to_name == "中央内院"
    assert main_legs[0].points[1] == routes.atlas(351, 619)  # First fork inside the gate.
    points = tuple(point for leg in main_legs for point in leg.points[1:])
    assert routes.atlas(127, 294) not in points
    assert routes.atlas(171, 570) not in points
    assert points.index(routes.atlas(230, 497)) < points.index(routes.atlas(264, 220)) < points.index(routes.atlas(365, 181))
    assert [routes.BRIDGE_MARKERS[p] for p in points if p in routes.BRIDGE_MARKERS] == list(routes.BRIDGE_MARKERS.values())
    assert main_legs[6].end[0] < main_legs[6].start[0]  # Westbound across the SE bridge.

    water_legs = [leg for leg in main_legs if leg.terrain == "water_crossing"]
    assert [(leg.from_name, leg.to_name) for leg in water_legs] == [("北侧横切入口", "东北斜桥前弯")]

    courtyard_legs = [leg for leg in main_legs if leg.terrain == "courtyard"]
    assert [leg.to_name for leg in courtyard_legs] == [
        "中央东南排",
        "中央东北角",
        "中央西北角",
        "中央西排",
        "中央内院",
    ]

    ext_legs = routes.build_route(include_northwest=True)
    assert ext_legs == main_legs

    for prev_leg, next_leg in zip(ext_legs, ext_legs[1:]):
        assert prev_leg.end == next_leg.start
    for leg in ext_legs:
        assert all(0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 for x, y in leg.points)
        assert leg.length > 0.0

    # Water crossing uses longer throttle / shorter coast; courtyard uses tighter throttle.
    assert water_legs[0].speed_profile.cruise_throttle_sec > main_legs[0].speed_profile.cruise_throttle_sec
    assert courtyard_legs[0].speed_profile.cruise_throttle_sec < main_legs[0].speed_profile.cruise_throttle_sec


def test_waypoint_geometry_and_stall_helpers():
    assert routes.bearing_deg((0.5, 0.5), (0.5, 0.4)) == pytest.approx(0.0, abs=1e-6)
    assert routes.bearing_deg((0.5, 0.5), (0.6, 0.5)) == pytest.approx(90.0, abs=1e-6)
    assert routes.bearing_deg((0.5, 0.5), (0.4, 0.5)) == pytest.approx(-90.0, abs=1e-6)
    assert routes.angle_diff_deg(10.0, 350.0) == pytest.approx(20.0, abs=1e-6)
    assert routes.angle_diff_deg(-170.0, 170.0) == pytest.approx(20.0, abs=1e-6)

    proj = routes.segment_progress((0.55, 0.45), (0.5, 0.5), (0.5, 0.4))
    assert proj["t_raw"] == pytest.approx(0.5, abs=1e-6)
    assert proj["deviation"] == pytest.approx(0.05, abs=1e-6)

    prog = routes.path_progress((0.6, 0.4), [(0.5, 0.5), (0.5, 0.4), (0.7, 0.4)])
    assert prog["segment_index"] == 1
    assert prog["fraction"] == pytest.approx(2 / 3, abs=1e-4)
    assert prog["closest"] == pytest.approx((0.6, 0.4), abs=1e-6)

    assert routes.is_stalled([(0.5, 0.5), (0.5005, 0.5002), (0.5002, 0.5004), (0.5004, 0.5003)])
    assert not routes.is_stalled([(0.5, 0.5), (0.502, 0.5), (0.505, 0.5), (0.508, 0.5)])


# ---------------------------------------------------------------------------
# 2. Vision detector tests
# ---------------------------------------------------------------------------


def test_interaction_filter_rejects_investigate_and_selects_drive():
    only_investigate = [TextHit("配合调查", 0.96, 0.62, 0.52, 0.08, 0.03)]
    res_inv = vision.filter_drive_interaction(only_investigate)
    assert res_inv.status == "investigate_rejected"
    assert res_inv.selected_hit is None

    only_drive = [TextHit("驾驶", 0.95, 0.62, 0.52, 0.06, 0.03)]
    res_drv = vision.filter_drive_interaction(only_drive)
    assert res_drv.status == "drive_ready"
    assert res_drv.selected_hit is not None
    assert res_drv.selected_hit.text == "驾驶"

    both = [
        TextHit("配合调查", 0.94, 0.62, 0.49, 0.08, 0.03),
        TextHit("驾驶", 0.93, 0.62, 0.55, 0.06, 0.03),
    ]
    res_both = vision.filter_drive_interaction(both)
    assert res_both.status == "ambiguous_both"
    assert res_both.selected_hit is not None
    assert res_both.selected_hit.text == "驾驶"
    assert res_both.investigate_hit is not None


def test_first_lit_star_needs_both_badge_and_star():
    from pathlib import Path


    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / "first_lit_star.png"
    frame = _blank_frame()
    frame[260:329, 125:254] = load_template(fixture)
    assert vision.detect_wanted_state(frame).active
    for region in (slice(125, 202), slice(213, 254)):
        partial = frame.copy()
        partial[:, region] = 0
        assert not vision.detect_wanted_state(partial).active


def test_wanted_star_detector_zero_vs_one_star():
    # Zero stars: dark gray unlit star contour must NOT trigger wanted state.
    zero_frame = _blank_frame()
    zero_frame[285:305, 223:244] = (120, 120, 120)
    zero_state = vision.detect_wanted_state(zero_frame)
    assert not zero_state.active
    assert zero_state.stars == 0

    # One star: glowing cyan star & badge in minimap wanted rim + optional banner.
    one_frame = _blank_frame()
    one_frame[284:315, 158:193] = (240, 220, 20)
    one_frame[285:305, 223:244] = (240, 220, 20)
    assert vision.detect_wanted_state(one_frame).active
    banner = [TextHit("通缉状态：部分行为被限制", 0.93, 0.12, 0.36, 0.16, 0.03)]
    one_state = vision.detect_wanted_state(one_frame, banner)
    assert one_state.active
    assert one_state.stars >= 1
    assert one_state.banner_detected


def test_police_car_detector_finds_lightbar_two_tone_and_badge():
    frame = _blank_frame()
    # Place police car on right side of field view (x ~ 1344 = 0.70 -> bearing ~ +14 deg)
    # White upper sedan body + dark lower body + gold door shield + red/blue roof lightbar.
    frame[440:490, 1270:1420] = (210, 210, 210)
    frame[490:540, 1270:1420] = (35, 35, 35)
    frame[475:510, 1320:1355] = (30, 190, 220)  # gold badge (BGR)
    frame[420:438, 1322:1346] = (30, 30, 255)   # red roof light
    frame[420:438, 1348:1372] = (255, 60, 20)   # blue roof light

    det = vision.detect_police_car(frame)
    assert det is not None
    assert det.bearing_deg > 5.0
    assert det.confidence >= 0.6
    assert det.red_pixels >= 8 and det.blue_pixels >= 8 and det.badge_pixels >= 10

    # Empty dark road has no police car.
    assert vision.detect_police_car(_blank_frame()) is None


def test_flag_popup_clock_vehicle_hud_and_tutorial_detectors():
    # Magenta race flag on map.
    map_frame = _blank_frame()
    map_frame[520:555, 920:955] = (170, 30, 230)  # magenta BGR
    flags = vision.detect_race_flag_candidates(map_frame)
    assert len(flags) == 1
    assert flags[0][0] == pytest.approx(937.5 / 1920, abs=0.01)

    panel_hits = [
        TextHit("车辆赛事", 0.95, 0.80, 0.14, 0.10, 0.03),
        TextHit("车队挑战", 0.92, 0.80, 0.18, 0.08, 0.02),
        TextHit("挑战时间：每天12点-0点", 0.91, 0.80, 0.56, 0.18, 0.02),
        TextHit("夜鸮车队", 0.95, 0.78, 0.60, 0.10, 0.03),
    ]
    assert vision.has_fleet_flag_panel(panel_hits)

    popup_hits = [
        TextHit("提示", 0.96, 0.50, 0.30, 0.05, 0.03),
        TextHit("夜鸮车队会在12:00至0:00期间出现，点击确认自动调整时间并追踪车队", 0.92, 0.50, 0.48, 0.40, 0.03),
        TextHit("取消", 0.95, 0.42, 0.68, 0.06, 0.03),
        TextHit("确认", 0.95, 0.58, 0.68, 0.06, 0.03),
    ]
    confirm_hit = vision.detect_tracking_popup(popup_hits)
    assert confirm_hit is not None and confirm_hit.text == "确认"

    # Clock 12:00 top, 06:00 left, 10:00 upper-left.
    p12 = vision.clock_target_point(12)
    p6 = vision.clock_target_point(6)
    p10 = vision.clock_target_point(10)
    assert p12[0] == pytest.approx(0.50, abs=1e-4)
    assert p12[1] < 0.44
    assert p6[0] < 0.50 and p6[1] == pytest.approx(0.44, abs=1e-4)
    assert p10[0] < 0.50 and p10[1] < 0.44

    assert vision.parse_time_display([TextHit("06:00 > 10:00", 0.95, 0.50, 0.44, 0.10, 0.03)]) == (10, 0)

    # Vehicle HUD via cyan gear + speedometer digits.
    hud_frame = _blank_frame()
    hud_frame[950:990, 850:890] = (230, 210, 30)  # cyan gear indicator
    hud_frame[955:985, 920:980] = (245, 245, 245)  # white speed digits
    assert vision.detect_vehicle_hud(hud_frame)
    assert not vision.detect_vehicle_hud(_blank_frame())

    # Tutorial & exit confirm.
    tut = vision.detect_tutorial_screen(
        [
            TextHit("探索指南", 0.96, 0.10, 0.06, 0.08, 0.03),
            TextHit("角色教学", 0.96, 0.50, 0.18, 0.10, 0.03),
            TextHit("前往", 0.95, 0.68, 0.28, 0.06, 0.03),
        ]
    )
    assert tut["in_guide"] and tut["role_tab"] is not None and tut["go_button"] is not None
    exit_hit = vision.detect_exit_confirm(
        [
            TextHit("确认退出教学？", 0.92, 0.50, 0.42, 0.20, 0.03),
            TextHit("取消", 0.95, 0.42, 0.62, 0.06, 0.03),
            TextHit("确认", 0.96, 0.58, 0.62, 0.06, 0.03),
        ]
    )
    assert exit_hit is not None and exit_hit.text == "确认"


# ---------------------------------------------------------------------------
# 3. Driving tests (duty cycle, water crossing, rock-stuck recovery & safe exit)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slow_cruise_duty_cycle_and_water_crossing(monkeypatch):
    sleep_mock = AsyncMock()
    monkeypatch.setattr(driving.asyncio, "sleep", sleep_mock)
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    water_leg = next(leg for leg in routes.build_route() if leg.terrain == "water_crossing")
    assert water_leg.terrain == "water_crossing"

    # Simulate a car aligned with each of the dry bank approaches.
    poses = []
    for a, b in zip(water_leg.points, water_leg.points[1:]):
        heading = routes.bearing_deg(a, b)
        for point in (a, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), b):
            poses.append((point, heading, True))
    fake_pose = AsyncMock(side_effect=poses)

    result = await driving.cruise_leg(game, water_leg, pose_reader=fake_pose)
    assert result.completed
    assert result.terrain == "water_crossing"
    assert result.pulses >= len(water_leg.points) - 1
    assert "w" in game.browser.input.key_downs
    assert "w" in game.browser.input.key_ups
    # Longer inputs still poll the meter instead of sleeping through the crossing.
    sleep_durations = [c.args[0] for c in sleep_mock.await_args_list]
    assert driving.PATROL_SPEED_CHECK_SEC in sleep_durations
    assert water_leg.speed_profile.cruise_throttle_sec not in sleep_durations
    assert game.browser.input.release.await_count >= 1


@pytest.mark.asyncio
async def test_gate_probe_crossing_does_not_turn_back_to_fork(monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[0]
    leg = replace(leg, points=leg.points[:2])
    poses = AsyncMock(side_effect=[((.512, .975), 341., True), ((.498, .918), 341., True)])
    result = await driving.cruise_leg(game, leg, pose_reader=poses)
    assert result.completed and result.pulses == 1
    assert game.browser.input.key_downs.count("w") == game.browser.input.key_ups.count("w") == 1
    assert "a" not in game.browser.input.key_downs


@pytest.mark.asyncio
async def test_patrol_start_calibrates_the_minimap_against_stopped_map_pose(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    game.patrol_landmark_offset = ("old_landmark", (.1, .1))
    expected = (.475, .916)
    uncalibrated = (.472, .901)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: .1)
    def landmark(_, *, with_name):
        assert with_name
        return "gate", uncalibrated
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", landmark)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")

    await vehicle_control.set_patrol_reference(game, expected, 273.)
    position, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=expected, patrol=True)

    assert seated and position == pytest.approx(expected)
    assert game.patrol_landmark_offset[0] == "gate"
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_patrol_relocalization_updates_the_offset_at_the_new_landmark(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    game.patrol_landmark_offset = ("gate", (.002, .013))
    expected = (.259, .780)
    raw = ("southwest", (.259, .765))
    readings = iter((None, raw, raw))
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: .1)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _, **_opts: next(readings))
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: None)
    brake = AsyncMock()
    monkeypatch.setattr(vehicle_control, "_brake_to_rest", brake)
    world_map = AsyncMock(return_value=(expected, 162.))
    monkeypatch.setattr(vehicle_control, "vehicle_map_fix", world_map)

    await vehicle_control.read_vehicle_pose(game, last_position=(.245, .772), map_fallback=True, patrol=True)
    position, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=expected, patrol=True)

    assert seated and position == pytest.approx(expected)
    assert game.patrol_landmark_offset[0] == "southwest"
    world_map.assert_awaited_once_with(game)
    brake.assert_not_awaited()


@pytest.mark.asyncio
async def test_patrol_fix_does_not_treat_reverse_displacement_as_the_nose_heading(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: (.45, .819))
    parked = AsyncMock(return_value=((.45, .819), 2.))
    monkeypatch.setattr(vehicle_control, "relocalize_patrol", parked)

    result = await vehicle_control.read_vehicle_pose(game, last_position=(.45, .810), patrol=True, map_fallback=True)

    assert result == ((.45, .819), 2., True)
    parked.assert_awaited_once_with(game, parked=True)


@pytest.mark.asyncio
async def test_open_patrol_road_keeps_using_good_minimap_motion_past_narrow_limit(monkeypatch):
    game = _make_fake_game()
    game.patrol_odometry_distance = .24
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_args, **_opts: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_step", lambda *_args, **_opts: (.010, -.005))
    monkeypatch.setattr(vehicle_control, "vehicle_map_fix", AsyncMock())
    game.gate_previous_mini = object()

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=(.24, .76), patrol=True)
    assert point is None and seated
    point, _, seated = await vehicle_control.read_vehicle_pose(
        game, last_position=(.24, .76), patrol=True, minimap_travel_limit=driving.OPEN_ROAD_MINIMAP_TRAVEL_LIMIT,
    )
    assert point == pytest.approx((.25, .755)) and seated
    vehicle_control.vehicle_map_fix.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_reverse_tracks_minimap_motion_instead_of_freezing_on_the_gate_icon(monkeypatch):
    game = _make_fake_game()
    game.gate_previous_mini = object()
    game.gate_last_fix_at = vehicle_control.time.monotonic()
    start = (.514, 1.011)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    landmark = Mock(return_value=start)
    motion = Mock(return_value=(.002, .009))
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", landmark)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_step", motion)

    position, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=start, motion_only=True)

    assert seated and position == pytest.approx((.516, 1.020))
    landmark.assert_not_called()
    assert motion.call_args.kwargs["patrol"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("road_match", [(.555, 1.310), None])
async def test_access_road_uses_consistent_motion_over_a_parallel_or_missing_road_fix(monkeypatch, road_match):
    game = _make_fake_game()
    start = (.543, 1.355)
    game.gate_previous_mini = object()
    game.gate_last_fix_at = vehicle_control.time.monotonic()
    road = Mock(return_value=road_match)
    motion = Mock(return_value=(.002, -.010))
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "20+")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", road)
    monkeypatch.setattr(vehicle_control, "_checkpoint_motion", motion)

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=start, pose_change_limit=.065)

    assert seated and point == pytest.approx((.545, 1.345))
    assert not game.gate_pose_estimated
    assert road.call_args.kwargs == {"radius": .095, "allow_low_contrast": True}
    assert motion.call_args.kwargs == {"max_distance": .060}
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_access_road_uses_dashboard_only_until_a_new_visual_fix_or_bridge_limit(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    now = 100.
    start = (.543, 1.355)
    recovered = (.543, 1.329)
    road = Mock(side_effect=[start, None, None, None, None, recovered])
    monkeypatch.setattr(vehicle_control, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", road)
    monkeypatch.setattr(vehicle_control, "_checkpoint_motion", Mock(return_value=None))
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: 0.)

    point, _, _ = await vehicle_control.read_vehicle_pose(game, last_position=start, road_bridge=True)
    assert point == start and not game.gate_pose_estimated
    now += .25
    stopped, _, _ = await vehicle_control.read_vehicle_pose(game, last_position=point)
    assert stopped is None and not game.gate_pose_estimated
    now += .25
    point, _, _ = await vehicle_control.read_vehicle_pose(game, last_position=point, road_bridge=True)
    assert point == pytest.approx((.543, 1.345)) and game.gate_pose_estimated
    now += .5
    point, _, _ = await vehicle_control.read_vehicle_pose(game, last_position=point, road_bridge=True)
    assert point == pytest.approx((.543, 1.335)) and game.gate_pose_estimated
    assert game.gate_last_fix_at == 100.
    now += .4
    lost, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=point, road_bridge=True)
    assert lost is None and seated and not game.gate_pose_estimated
    now += .1
    point, _, _ = await vehicle_control.read_vehicle_pose(game, last_position=point, road_bridge=True)
    assert point == recovered and not game.gate_pose_estimated
    assert game.gate_last_fix_at == now
    game.press.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [1., 7.])
async def test_patrol_reuses_parked_world_fix_during_short_minimap_loss(monkeypatch, age):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    point = (.263, .604)
    game.last_parked_world_map = (vehicle_control.time.monotonic() - age, point, _blank_frame())
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda *_: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: None)
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: 0.)

    result = await vehicle_control.read_vehicle_pose(game, last_position=point, patrol=True)

    assert result == (point if age < 6. else None, 0., True)
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_patrol_recovers_a_missing_live_fix_from_the_last_world_map_anchor(monkeypatch):
    game = _make_fake_game()
    anchor = (.271, .659)
    game.patrol_map_anchor = anchor, np.zeros((176, 176), dtype=np.uint8)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: None)
    monkeypatch.setattr(vehicle_control, "_checkpoint_motion", lambda *_: (.006, -.021))

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=(.273, .651), patrol=True)

    assert seated and point == pytest.approx((.277, .638))
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_patrol_rejects_a_parallel_road_fix_that_disagrees_with_minimap_motion(monkeypatch):
    game = _make_fake_game()
    game.gate_previous_mini = object()
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: (.396, .789))
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_step", lambda *_, **_opts: (-.004, -.007))

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=(.430, .835), patrol=True)

    assert seated and point == pytest.approx((.426, .828))
    assert game.patrol_odometry_distance == pytest.approx(np.hypot(.004, .007))


@pytest.mark.asyncio
async def test_patrol_blends_small_template_corrections_into_measured_motion(monkeypatch):
    game = _make_fake_game()
    game.gate_previous_mini = object()
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: (.414, .828))
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_step", lambda *_, **_opts: (-.004, -.007))

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=(.430, .835), patrol=True)

    assert seated and point == pytest.approx((.423, .828))
    assert game.patrol_odometry_distance == 0.


@pytest.mark.asyncio
async def test_crawl_rejects_a_large_one_frame_position_jump_even_without_optical_flow(monkeypatch):
    game = _make_fake_game()
    game.patrol_last_pose_at = vehicle_control.time.monotonic()
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: (.390, .835))

    point, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=(.430, .835), patrol=True)

    assert seated and point is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("shift", "require_reference"), [(.003, False), (.013, False), (.003, True)])
async def test_parked_checkpoint_requires_two_agreeing_minimap_fixes(monkeypatch, shift, require_reference):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    checkpoint = routes.build_route()[0].end
    second = checkpoint[0] + shift, checkpoint[1]
    match = Mock(side_effect=[checkpoint, second])
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", match)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: np.radians(282.))
    game.gate_heading_bias = 3.
    game.patrol_odometry_distance = .24

    result = await vehicle_control.reanchor_patrol_checkpoint(
        game, checkpoint, checkpoint, 285., _blank_frame(), require_reference=require_reference,
    )

    assert match.call_count == (0 if require_reference else 2)
    if shift < .007 and not require_reference:
        assert result == (second, pytest.approx(285.))
        assert game.patrol_odometry_distance == 0.
        assert game.gate_previous_mini.shape == (176, 176)
    else:
        assert result is None
        assert game.patrol_odometry_distance == .24
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_map_confirmed_checkpoint_crop_reanchors_a_later_browser_visit(monkeypatch, tmp_path):
    from cloud_nte.game.modules.overworld import overworld_patrol

    first = _make_fake_game()
    first.browser.profile = tmp_path
    first.gate_previous_mini = np.full((176, 176), 37, dtype=np.uint8)
    checkpoint = routes.build_route()[0].end
    actual = checkpoint[0], checkpoint[1] - .016
    vehicle_control.remember_patrol_checkpoint(first, checkpoint, actual)

    later = _make_fake_game()
    later.browser.profile = tmp_path
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: np.radians(285.))
    match = Mock(return_value=None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", match)
    flow = Mock(side_effect=[(.005, -.004), (-.005, .004)] * 2)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_step", flow)
    result = await vehicle_control.reanchor_patrol_checkpoint(
        later, actual, checkpoint, 285., _blank_frame(), require_reference=True,
    )

    assert result == (pytest.approx((actual[0] + .005, actual[1] - .004)), pytest.approx(285.))
    assert later.patrol_local_checkpoints == 1
    match.assert_not_called()
    later.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_patrol_brakes_in_the_10_to_19_band_even_on_a_straight(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    game.gate_speed_band = "10-19"
    leg = routes.RouteLeg(3, "直路", "停车点", "road", ((.5, .7), (.5, .5)),
                          routes.build_route()[0].speed_profile)
    poses = AsyncMock(side_effect=[((.5, y), 0., True) for y in (.7, .68, .66, .535, .5)])

    result = await driving.cruise_leg(game, leg, stop_at_end=True, pose_reader=poses)

    assert result.completed
    assert game.browser.input.held_log == [("Space", .10)] * 4
    assert "w" not in game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize("second_speed", ["1-9", "unknown"])
async def test_patrol_takes_the_first_camp_bend_at_rolling_crawl_speed(monkeypatch, second_speed):
    from dataclasses import replace

    game = _make_fake_game()
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    leg = routes.build_route()[0]
    leg = replace(leg, points=leg.points[:4])
    readings = iter([((.459, .909), 307., "10-19"), ((.452, .901), 318., second_speed), (leg.end, 325., "1-9")])

    async def pose(game, *, last_position):
        position, heading, game.gate_speed_band = next(readings)
        return position, heading, True

    result = await driving.cruise_leg(game, leg, first_waypoint=3, pose_reader=pose)

    assert result.completed
    brakes = [seconds for key, seconds in game.browser.input.held_log if key == "Space"]
    assert brakes[0] == .16
    assert len(brakes) == (2 if second_speed == "unknown" else 1)
    assert "w" not in game.browser.input.key_downs


@pytest.mark.asyncio
async def test_northward_stop_at_the_fork_starts_with_left_steering_from_rest(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    parked = (.524, .938)
    route = routes.build_route()[0]
    leg = replace(route, points=(parked, route.points[2]))
    readings = AsyncMock(side_effect=[(parked, 4., True), (leg.end, 298., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=parked)

    assert result.completed
    assert game.browser.input.key_downs == ["a", "w"]
    assert game.browser.input.key_ups == ["w", "a"]


@pytest.mark.asyncio
async def test_round108_fork_uses_one_limited_power_pulse_to_get_rolling(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)
    original = routes.build_route()[0]
    parked = (.51506965, .95934994)
    leg = replace(original, points=(parked, original.points[2]))
    poses = AsyncMock(side_effect=[(parked, 344.74, True), (leg.end, 307., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=poses, start_position=parked)

    assert result.completed
    power.assert_awaited_once_with(game, "w", .48, steer="a")


@pytest.mark.asyncio
@pytest.mark.parametrize(("parked", "heading"), [
    ((.51507, .95935), 353.66),
    ((.51072, .95065), 358.73),
])
async def test_surveyed_gate_parking_reuses_the_manual_fork_maneuver_once(monkeypatch, parked, heading):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    original = routes.build_route()[0]
    leg = replace(original, points=(parked, original.points[2]))
    poses = AsyncMock(side_effect=[(parked, heading, True), (leg.end, 297., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=poses, start_position=parked)

    assert result.completed and result.pulses == 1
    assert game.browser.input.key_downs == ["a", "w", "a", "a", "a", "s", "w", "d", "d", "s"]
    assert game.browser.input.key_ups == ["a", "a", "w", "a", "a", "s", "d", "d", "w", "s"]


@pytest.mark.asyncio
async def test_round98_fork_progress_follows_the_lane_after_passing_the_first_corner(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    parked = (.5194, .9593)
    original = routes.build_route()[0]
    leg = replace(original, points=(parked, *original.points[2:5]))
    on_north_lane = (.459, .879)
    readings = AsyncMock(side_effect=[
        (parked, 352., True), ((.493, .914), 328., True),
        (on_north_lane, 312., True), (on_north_lane, 312., True),
        ((.441, .861), 300., True), (leg.end, 350., True),
    ])

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=parked)

    assert result.completed and result.pulses == 3
    assert game.browser.input.held_log[-1] == ("Space", .40)
    assert game.browser.input.key_ups[-1] == "d"


@pytest.mark.asyncio
async def test_round101_fork_progress_uses_motion_into_the_next_lane_over_nose_angle(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    original = routes.build_route()[0]
    leg = replace(original, points=(south_gate.FORK_APPROACH, *original.points[2:6], routes.atlas(281, 522)))
    approaching = (.437, .875)
    on_outgoing_lane = (.419, .809)
    poses = AsyncMock(side_effect=[
        (approaching, 318., True), (on_outgoing_lane, 34., True),
        (on_outgoing_lane, 34., True), (on_outgoing_lane, 34., True),
        (leg.end, 317., True),
    ])

    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    result = await driving.cruise_leg(game, leg, pose_reader=poses, first_waypoint=3, start_position=approaching)

    assert result.completed and result.pulses <= 2
    assert "s" not in game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize("off_road", [False, True])
async def test_round110_fork_brakes_for_right_turn_or_backs_up_if_already_off_road(monkeypatch, off_road):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    reverse = AsyncMock()
    throttle = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    monkeypatch.setattr(driving, "pulse_throttle", throttle)
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[3:5])
    position, heading = ((.398, .857), 312.) if off_road else ((.437, .883), 291.)
    readings = AsyncMock(side_effect=[(position, heading, True), (leg.end, 0., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=position)

    assert result.completed
    throttle.assert_not_awaited()
    if off_road:
        assert reverse.await_args.kwargs["turn_error"] > 85
        assert reverse.await_args.kwargs["reverse_sec"] == .85
    else:
        reverse.assert_not_awaited()
        assert game.browser.input.held_log == [("Space", .40)]
        assert game.browser.input.key_downs == game.browser.input.key_ups == ["d"]


@pytest.mark.asyncio
async def test_round111_fork_does_not_advance_from_the_grass_beside_short_corner(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[3:6])
    off_road = (.427, .852)
    readings = AsyncMock(side_effect=[(off_road, 13., True), (leg.points[1], 0., True), (leg.end, 315., True)])
    creep = AsyncMock()
    monkeypatch.setattr(driving, "_creep_through_fork", creep)

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=off_road)

    assert result.completed
    creep.assert_awaited_once_with(game, "d")


@pytest.mark.asyncio
async def test_round111_fork_uses_one_traction_pulse_after_reversing_to_grass_edge(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[4:7])
    stopped = (.4228013, .8654155)
    readings = AsyncMock(side_effect=[(stopped, 57., True), (leg.points[1], 315., True), (leg.end, 313., True)])
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=stopped)

    assert result.completed
    power.assert_awaited_once_with(game, "w", .62, steer="a")


@pytest.mark.asyncio
async def test_blocked_fork_can_back_up_briefly_to_swing_nose_left(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())

    await driving.recover_from_stuck(game, 1, at_entry=True, turn_error=-106.,
                                     reverse_sec=.65, steer_while_reversing=True)

    assert game.browser.input.key_downs == ["s", "d"]
    assert game.browser.input.key_ups == ["d", "s"]


@pytest.mark.asyncio
async def test_patrol_releases_power_before_braking_at_speed_limit(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(driving, "cruiser_speed_band", lambda _: "10-19")
    events = Mock()
    events.attach_mock(ctl.key_down, "press")
    events.attach_mock(ctl.key_up, "release")
    events.attach_mock(ctl.hold, "hold")

    await driving._patrol_power(game, "w", .68, steer="d")

    assert events.mock_calls == [call.press("d"), call.press("w"), call.release("w"),
                                 call.hold("Space", .14), call.release("d")]
    driving.asyncio.sleep.assert_awaited_once_with(driving.PATROL_SPEED_CHECK_SEC)


@pytest.mark.asyncio
async def test_patrol_coasts_after_a_start_enters_the_crawl_band(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    monkeypatch.setattr(driving, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    await driving._patrol_power(game, "w", .42)

    assert game.gate_speed_band == "1-9"
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.asyncio
async def test_aligned_stretch_checks_speed_without_relocalizing(monkeypatch):
    game = _make_fake_game()
    bands = iter(("1-9", "10-19"))
    monkeypatch.setattr(driving, "cruiser_speed_band", lambda _: next(bands))
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    locate = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", locate)

    assert await driving._roll_straight(game, .28, .22) == 1

    assert game.frame.await_count == 2
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    game.browser.input.hold.assert_awaited_once_with("Space", .10)
    locate.assert_not_awaited()


@pytest.mark.asyncio
async def test_open_road_keeps_fifteen_and_taps_left_shift_above_it(monkeypatch):
    game = _make_fake_game()
    speeds = iter((12, 15, 16))
    monkeypatch.setattr(driving, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(driving, "patrol_speed_kmh", lambda *_: next(speeds))
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    await driving._roll_straight(game, .28, .22, road_speed=True)

    assert game.frame.await_count == 3
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    game.browser.input.hold.assert_awaited_once_with("ShiftLeft", .10)


@pytest.mark.asyncio
async def test_patrol_start_holds_light_throttle_through_two_and_four_kmh(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    speeds = iter((2, 4, 5))
    monkeypatch.setattr(driving, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(driving, "patrol_speed_kmh", lambda *_: next(speeds))
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    await driving._patrol_power(game, "w", .60)

    assert game.frame.await_count == 3
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    game.browser.input.hold.assert_not_awaited()


def test_south_gate_needs_clearance_at_the_replayed_left_pillar():
    assert not south_gate._centered_recovery_line((.4970283, 1.0479082), 16.504)
    assert not south_gate._has_gate_line((.5025525, 1.0109989), 355.84)


@pytest.mark.asyncio
async def test_patrol_releases_power_when_the_speed_frame_never_arrives():
    game = _make_fake_game()
    capture_pending = asyncio.Event()

    async def wait_for_capture(**_):
        await capture_pending.wait()

    game.frame = AsyncMock(side_effect=wait_for_capture)

    await asyncio.wait_for(driving._patrol_power(game, "w", .30, steer="d"), 1.)

    assert game.browser.input.key_downs == ["d", "w"]
    assert game.browser.input.key_ups == ["w", "d"]


@pytest.mark.asyncio
async def test_aligned_car_backs_up_without_steering(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    speed_wait = AsyncMock(return_value=True)
    monkeypatch.setattr(driving, "_patrol_speed_wait", speed_wait)

    await driving.recover_from_stuck(game, 2, turn_error=6., reverse_sec=.75, steer_while_reversing=True)

    assert game.browser.input.key_downs == game.browser.input.key_ups == ["s"]
    speed_wait.assert_awaited_once_with(game, .75)


@pytest.mark.asyncio
@pytest.mark.parametrize("reuse_map", [True, False])
async def test_stopped_patrol_failure_pairs_the_scene_with_its_world_map(monkeypatch, reuse_map):
    game = _make_fake_game()
    point = (.3348, .7557)
    map_frame = game.frame.return_value
    if reuse_map:
        game.last_parked_world_map = vehicle_control.time.monotonic(), point, map_frame
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: True)
    game.capture_evidence = AsyncMock(side_effect=["scene.png", "map.png"])

    with pytest.raises(TaskError) as error:
        await vehicle_control.safe_abort(game, "route_blocked", "卡点", leg=routes.build_route()[0], position=point)

    scene, world_map = game.capture_evidence.await_args_list
    assert error.value.details["evidence"] == "scene.png"
    assert error.value.details["map_evidence"] == "map.png"
    assert world_map.args[0] == f"{scene.args[0]}_map"
    assert world_map.kwargs["frame"] is map_frame
    game.browser.input.release.assert_awaited_once()
    assert [item.args[0] for item in game.press.await_args_list] == ([] if reuse_map else ["m", "Escape"])
    assert getattr(game, "vehicle_map_opens", 0) == int(not reuse_map)


@pytest.mark.asyncio
@pytest.mark.parametrize("same_target", [True, False])
async def test_patrol_resume_reuses_the_map_captured_at_the_blocked_waypoint(monkeypatch, same_target):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    leg = routes.build_route()[0]
    waypoint = 8
    position, heading = (.388, .747), 322.
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: True)
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix", lambda _: (position, np.radians(heading)))
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: .2)
    monkeypatch.setattr(vehicle_control, "_checkpoint_motion", lambda *_: (.001, .001))

    with pytest.raises(TaskError) as error:
        await vehicle_control.safe_abort(game, "route_blocked", "卡点", leg=leg,
                                         waypoint_index=waypoint, position=position)

    assert error.value.details["map_pose"] == {"position": list(position), "heading": heading}
    target = leg.points[waypoint if same_target else waypoint - 1]
    resumed = await vehicle_control.resume_segment_stop(game, leg.index, target=target, leg_start=False)

    assert resumed == ((position, heading) if same_target else None)
    assert [press.args[0] for press in game.press.await_args_list] == ["m", "Escape"]


@pytest.mark.asyncio
async def test_space_probe_keeps_w_held_while_releasing_and_reapplying_brake(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import road_survey

    game = _make_fake_game()
    ctl = game.browser.input
    monkeypatch.setattr(road_survey.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(road_survey, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(vision, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(vision, "cruiser_speed_band", Mock(side_effect=["zero", "zero", "1-9", "zero"]))
    events = Mock()
    events.attach_mock(ctl.key_down, "press")
    events.attach_mock(ctl.key_up, "release")
    events.attach_mock(ctl.release, "release_all")

    result = await road_survey.sample_brake_gate(game, "w")

    assert events.mock_calls == [call.press("Space"), call.press("w"), call.release("Space"),
                                 call.press("Space"), call.release_all()]
    assert result["speed_bands"] == {"brake_held": "zero", "near_reapply": "1-9", "brake_reapplied": "zero"}


@pytest.mark.asyncio
@pytest.mark.parametrize("first_m_missed", [False, True])
async def test_vehicle_map_retries_m_only_if_still_in_stopped_car(monkeypatch, first_m_missed):
    game = _make_fake_game()
    parked = game.frame.return_value
    parked.video_frames = 10
    next_parked = SimpleNamespace(pixels=parked.pixels, video_frames=11)
    world_map = SimpleNamespace(pixels=np.full_like(parked.pixels, 32), width=1920, height=1080, video_frames=12)
    frames = [parked, next_parked, world_map] if first_m_missed else [parked, world_map]
    game.frame.side_effect = [*frames, world_map, world_map]
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: pixels is world_map.pixels)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda pixels: pixels is parked.pixels)
    monkeypatch.setattr(vehicle_control, "centered_road_map_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "south_gate_map_fix", lambda _: ((.512, .96), 0.))

    assert await vehicle_control.vehicle_map_fix(game) == ((.512, .96), 0.)
    assert game.vehicle_map_opens == 1

    presses = [call("m", settle=.5)]
    if first_m_missed:
        presses.append(call("m", settle=.65))
    assert game.press.await_args_list == [*presses, call("Escape", settle=.40)]
    game.wait_text.assert_not_awaited()
    game.tap.assert_awaited_once_with(.05, .369, settle=.35)


@pytest.mark.parametrize("delayed_ocr", [False, True])
async def test_vehicle_map_fade_or_slow_ocr_rechecks_controls_in_same_opening(monkeypatch, delayed_ocr):
    game = _make_fake_game()
    dark = game.frame.return_value
    world = SimpleNamespace(pixels=np.full_like(dark.pixels, 32))
    # The NAS capture was still fading when OCR began. The controls were
    # already visible on the first fresh frame after that single slow miss.
    game.frame.side_effect = [dark] * (4 if delayed_ocr else 2) + [world] * 3
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "都市闲趣")
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: pixels is world.pixels)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: False)
    monkeypatch.setattr(vehicle_control, "centered_road_map_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix", lambda _: ((.124, .777), math.radians(325)))

    assert await vehicle_control.vehicle_map_fix(game) == ((.124, .777), 325.)
    assert game.wait_text.await_count == int(delayed_ocr)
    assert all(c == call(fresh=True) for c in game.frame.await_args_list)
    assert game.vehicle_map_opens == 1 and not game.vehicle_map_visible
    assert [c.args[0] for c in game.press.await_args_list] == ["m", "Escape"]
    game.tap.assert_awaited_once_with(.05, .369, settle=.35)


@pytest.mark.parametrize(("profile", "delay", "misses"), [
    ("balanced", 14.2, 1), ("low_cpu", 24., 1), ("balanced", .9, 5),
])
async def test_parked_map_waits_for_late_label_without_toggling_map(monkeypatch, profile, delay, misses):
    from cloud_nte.game.common import visual

    game = _make_fake_game()
    game.ctx.ocr_profile = profile
    game.wait_text = visual.VisualGame.wait_text.__get__(game)
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(visual, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: False)

    async def tick(seconds):
        clock.now += seconds

    async def delayed_label(label, region, *, fresh, contains):
        assert label == "都市闲趣" and region == vehicle_control.MAP_LABEL and contains
        if game.find.await_count <= misses:
            assert fresh
            clock.now += delay
            return None
        assert not fresh  # Check the exact frame already cleared by the account guard.
        return TextHit(label, .99, .05, .9, .05, .05)

    monkeypatch.setattr(vehicle_control.asyncio, "sleep", tick)
    game.find.side_effect = delayed_label
    assert await vehicle_control._wait_for_parked_map(game) is game.frame.return_value
    assert game.find.await_count == misses + 1
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()


def _bridge_map_game(monkeypatch):
    from pathlib import Path


    game = _make_fake_game()
    parked = game.current.pixels
    parked[944:998, 900:1040] = load_template(
        Path(__file__).parent / "fixtures/overworld_v2/north_slope_zero_meter.png"
    )
    assert vehicle_control.stopped_police_meter(parked)
    game.patrol_map_relocalizations = 0
    game.camp_waits = []
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "未看到地图", details={
        "expected_text": "都市闲趣", "region": vehicle_control.MAP_LABEL, "ocr_misses": 5,
        "timeout_seconds": 7, "focus": {"has_focus": True, "active_tag": "VIDEO"},
    })
    game.texts.side_effect = lambda region, **_: (
        [TextHit("Enter", .98, .1, .9, .1, .05)] if region == vehicle_control.MAP_LABEL else []
    )
    game.find = VisualGame.find.__get__(game)
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    return game


async def test_bridge_stop_recovers_two_missed_presses_without_using_the_driving_estimate(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import camp_drive

    game = _bridge_map_game(monkeypatch)
    parked = game.current.pixels
    world = _blank_frame()

    async def capture(*, fresh):
        assert fresh
        pixels = world if game.press.await_count == 3 else parked
        game.current = SimpleNamespace(pixels=pixels, video_frames=game.frame.await_count)
        return game.current

    game.frame.side_effect = capture
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: pixels is world)
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix",
                        lambda _: (routes.CAMP_NORTHEAST_BRIDGE_STOP, math.radians(155.)))
    car = camp_drive.CampCar(game, None, (.862243, .295684), 212.609)
    await car.wait_at_stop(routes.build_demo_route()[8], 2)

    assert [c.args[0] for c in game.press.await_args_list] == ["m", "m", "m", "Escape"]
    assert game.wait_text.await_count == 1
    assert game.vehicle_map_opens == game.patrol_map_relocalizations == 1
    assert not game.vehicle_map_visible
    assert game.camp_waits[0]["map_pose"] == {
        "position": routes.CAMP_NORTHEAST_BRIDGE_STOP, "heading": pytest.approx(155.),
    }


@pytest.mark.parametrize("last", ["stale", "unchanged", "unknown", "map", "logout", "no_video", "conflicting"])
async def test_parked_map_retry_requires_two_fresh_stopped_frames(monkeypatch, last):
    game = _bridge_map_game(monkeypatch)
    stopped = SimpleNamespace(pixels=game.current.pixels, video_frames=101)
    hidden = SimpleNamespace(pixels=_blank_frame(), video_frames=100)
    final = SimpleNamespace(pixels=stopped.pixels, video_frames=102, stale=last == "stale")
    if last == "unchanged":
        final.video_frames = stopped.video_frames
    if last in {"unknown", "map"}:
        final.pixels = _blank_frame()
    if last == "map":
        monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: pixels is final.pixels)
    if last == "logout":
        game.texts.side_effect = [[], [TextHit("账号已在其他设备登录，此客户端被强制下线", .99, .5, .5, .4, .04)]]
    if last == "conflicting":
        game.texts.side_effect = lambda region, **_: (
            [TextHit("都市闲趣", .98, .1, .9, .1, .05)] if region == vehicle_control.MAP_LABEL else []
        )
    if last == "no_video":
        final = TaskError("no_video", "断流")
    game.frame.side_effect = [hidden] * 4 + [stopped, final]

    if last == "map":
        assert await vehicle_control._open_stopped_map(game) is final
    else:
        with pytest.raises(TaskError) as raised:
            await vehicle_control._open_stopped_map(game)
        if last in {"stale", "unchanged", "unknown", "conflicting"}:
            assert raised.value.details["map_open_state"] == last
        else:
            assert raised.value.code == ("account_in_use" if last == "logout" else "no_video")
        assert not getattr(game, "vehicle_map_opens", 0)
    game.press.assert_awaited_once_with("m", settle=.5)
    game.tap.assert_not_awaited()


async def test_step_keeps_map_timeout_pixels_and_raw_ocr_before_f1(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from cloud_nte.game.runner import execute_steps
    from cloud_nte.planning.routine import RoutineConfig

    game = _bridge_map_game(monkeypatch)
    game.ctx.emit = Mock()
    game.ctx.run_id = "fixture"
    game.ctx.artifact_dir = tmp_path
    game.ctx.diagnostics = {"screenshots": False}
    game.evidence = {}
    game.capture_evidence = VisualGame.capture_evidence.__get__(game)
    parked = game.current.pixels

    async def capture(*, fresh):
        game.current = SimpleNamespace(pixels=parked, data=b"", video_frames=game.frame.await_count)
        return game.current

    async def drive(game, *args, **kwargs):
        await vehicle_control.vehicle_map_fix(game)

    async def clear(game, *, from_driver):
        assert from_driver and len(game.evidence) == 1
        game.current = SimpleNamespace(pixels=_blank_frame(), data=b"")
        game.frame.side_effect = None
        game.frame.return_value = game.current
        return {"wanted_cleared": True, "stars": 0}

    game.frame.side_effect = capture
    monkeypatch.setattr(workflow, "pickup_with_retries", AsyncMock(return_value={"boarding": {}}))
    monkeypatch.setattr(workflow, "collect_patrol_pickups", lambda *_: nullcontext())
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", drive)
    monkeypatch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    result = await execute_steps(game, RoutineConfig(), ["overworld_v2"])

    step = result["steps"][0]
    assert step["code"] == "game_page_not_recognized"
    details = step["details"]
    assert details["recovery"]["wanted_cleared"]
    assert details["map_open_presses"] == 3 and details["map_open_state"] == "stopped"
    assert details["map_ocr"] == [{"text": "Enter", "score": .98}]
    assert details["ocr_misses"] == 5 and details["focus"]["active_tag"] == "VIDEO"
    assert details["screenshot_source"] == "before_wanted_recovery"
    assert list(game.evidence.values()) == [details["screenshot"]]
    assert np.array_equal(load_template(tmp_path / details["screenshot"]), parked)
    assert [c.args[0] for c in game.press.await_args_list] == ["m", "m", "m"]
    game.tap.assert_not_awaited()
    game.drag.assert_not_awaited()


async def test_late_map_controls_behind_forced_logout_do_not_authorize_zoom(monkeypatch):
    game = _make_fake_game()
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "地图确认失败")
    game.texts.return_value = [TextHit("账号已在其他设备登录，此客户端被强制下线", .99, .5, .5, .4, .04)]
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", Mock(side_effect=[False] * 5 + [True]))
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: False)

    with pytest.raises(TaskError) as failure:
        await vehicle_control.vehicle_map_fix(game)

    assert failure.value.code == "account_in_use"
    assert game.browser.input.releases
    game.press.assert_awaited_once_with("m", settle=.5)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("code", ["game_page_not_recognized", "account_in_use", "no_video"])
async def test_vehicle_map_unconfirmed_or_interrupted_does_not_send_more_inputs(monkeypatch, code):
    game = _make_fake_game()
    game.wait_text.side_effect = TaskError(code, "地图确认失败")
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: False)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: False)

    with pytest.raises(TaskError) as failure:
        await vehicle_control.vehicle_map_fix(game)

    assert failure.value is game.wait_text.side_effect
    assert game.frame.await_count == 4 + (code == "game_page_not_recognized")
    assert not getattr(game, "vehicle_map_opens", 0)
    game.press.assert_awaited_once_with("m", settle=.5)
    game.tap.assert_not_awaited()
    game.drag.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("heading", [None, 297.])
async def test_patrol_keeps_rolling_through_ordinary_photo_handoffs(monkeypatch, heading):
    game = _make_fake_game()
    itinerary = routes.build_route()
    cruise = AsyncMock(side_effect=[
        driving.CruiseResult(leg.index, leg.from_name, leg.to_name, leg.terrain, leg.end, 0, 0, True, heading=heading)
        for leg in itinerary
    ])
    brake = AsyncMock()
    photos = AsyncMock()
    monkeypatch.setattr(driving, "cruise_leg", cruise)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)
    reanchor = AsyncMock(return_value=(itinerary[0].end, 297.))
    monkeypatch.setattr(driving, "relocalize_patrol", reanchor)

    await driving.cruise_route(game, itinerary, on_leg_done=photos)

    assert [leg.index for leg, call in zip(itinerary, cruise.await_args_list) if call.kwargs["stop_at_end"]] == [1, 4, 8, 12, 13]
    assert brake.await_count == 4
    if heading is None:
        reanchor.assert_awaited_once_with(game, parked=True)
    else:
        reanchor.assert_not_awaited()
    assert photos.await_count == len(itinerary)


@pytest.mark.asyncio
async def test_patrol_reuses_a_planned_stop_to_reanchor_the_next_leg(monkeypatch):
    game = _make_fake_game()
    game.patrol_odometry_distance = .26
    itinerary = routes.build_route()[7:9]
    cruise = AsyncMock(side_effect=[
        driving.CruiseResult(leg.index, leg.from_name, leg.to_name, leg.terrain, leg.end, 0, 0, True)
        for leg in itinerary
    ])
    position = (itinerary[0].end[0] + .005, itinerary[0].end[1])
    relocalize = AsyncMock(return_value=(position, 135.))
    monkeypatch.setattr(driving, "cruise_leg", cruise)
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(driving, "relocalize_patrol", relocalize)

    await driving.cruise_route(game, itinerary)

    relocalize.assert_awaited_once_with(game, parked=True)
    assert cruise.await_args_list[1].kwargs["start_position"] == position
    assert cruise.await_args_list[1].kwargs["initial_heading"] == 135.


def test_west_entry_rejoins_the_centerline_before_driving_past_the_crates():
    start, end = routes.build_route()[0].points[-2:]
    car = (.332, .744)
    aim = driving.lane_aim(car, start, end, heading=276., lookahead=.020, centerline_tolerance=.005)
    projected = routes.segment_progress(car, start, end)
    correction = routes.segment_progress(aim, start, end)

    assert projected["t_raw"] < correction["t_raw"] < 1.
    assert correction["deviation"] < .001


@pytest.mark.asyncio
async def test_left_turn_shoulder_recovery_backs_toward_the_road_before_retrying(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[0]
    leg = routes.RouteLeg(leg.index, leg.from_name, leg.to_name, leg.terrain, leg.points[:8], leg.speed_profile)
    shoulder = (.40055, .74505)
    pose = AsyncMock(side_effect=[(shoulder, 323., True), (leg.end, 308., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, first_waypoint=7, start_position=shoulder, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["reverse_sec"] == 1.30
    assert reverse.await_args.kwargs["turn_error"] < 0
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
async def test_red_box_east_fork_start_trims_heading_before_pulling_forward(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    stop = (.52615, .96290)
    leg = routes.RouteLeg(1, "门内停车区", "门内岔口", "road", (stop, routes.INNER_FORK),
                          routes.build_route()[0].speed_profile)
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    readings = AsyncMock(side_effect=[(stop, 16.5, True), (routes.INNER_FORK, 320., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=readings, start_position=stop)

    assert result.completed
    assert reverse.await_args.kwargs["reverse_sec"] == .90
    assert reverse.await_args.kwargs["turn_error"] <= -55.
    assert "w" not in game.browser.input.key_downs


def test_signpost_pose_rejoins_current_lane_before_its_next_bend():
    start, end = routes.build_route()[0].points[2:4]
    for offset in (-.014, .014):
        car = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2 + offset)
        aim = driving.lane_aim(car, start, end, entry_turn=True)
        projected = routes.segment_progress(car, start, end)
        correction = routes.segment_progress(aim, start, end)
        assert correction["deviation"] < 1e-8
        assert projected["t_raw"] < correction["t_raw"] < 1.


def test_north_turn_rejoins_the_road_at_a_shallow_angle_before_the_water_approach():
    before_water = routes.build_route()[2].points
    start, end = before_water[-2:]
    crossing = routes.build_route()[3].points[1]
    position = (.573891, .239969)
    aim = driving.lane_aim(position, start, end, outgoing=crossing, heading=104.)

    assert routes.segment_progress(aim, end, crossing)["t_raw"] > 0.
    assert abs(routes.angle_diff_deg(routes.bearing_deg(position, aim), 104.)) < 40.


@pytest.mark.parametrize(("band", "kmh", "remaining", "point", "expected"), [
    ("zero", 0, .060, (.519, 1.019), "power"),
    ("10-19", 10, .055, (.519, 1.014), "coast"),
    ("10-19", 10, .008, (.519, .967), "brake"),
    ("20+", 54, .095, (.519, 1.054), "brake"),
    ("1-9", 4, .060, None, "brake"),
])
def test_measured_gate_runup_pedal_uses_stopping_distance(band, kmh, remaining, point, expected):
    motion = south_gate.LongitudinalMotion()
    sample = south_gate.SpeedSample(1., point, 0., band, kmh)
    motion.observe(sample)
    assert south_gate._entrance_pedal(sample, motion, remaining) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("crossing_only", [False, True])
async def test_gate_measured_entry_releases_throttle_before_live_reads(monkeypatch, crossing_only):
    game = _make_fake_game()
    game.gate_crossing_only = crossing_only
    game.gate_map_reads = {"doorway": 1}
    game.gate_speed_band = "zero"
    samples = iter([((.520, 1.014), 0., True), ((.520, .980), 0., True),
                    ((.520, .966), 1., True)])

    async def read(game, *args, **kwargs):
        assert game.browser.input.held_log and "w" not in game.browser.input.key_downs
        game.gate_speed_band = "1-9"
        return next(samples)

    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_post_correction", AsyncMock(return_value=None))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=((.520, .961), 1.)))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    point, _, crossing, _ = await south_gate._align_and_cross(game, initial_pose=((.520, 1.025), 0.))
    assert point == (.520, .961) and crossing["whole_car_heading"] == 1.
    assert crossing["speed_band"] == "1-9" and crossing["position_source"] == "minimap"
    assert crossing["evidence"] and crossing["clearance_evidence"] and crossing["speed_evidence"]
    assert [part["mode"] for part in crossing["motion"]] == ["pulse_and_coast", "brake"]
    assert not game.browser.input.key_downs
    assert game.browser.input.held_log[0] == ("w", .75)
    assert all(seconds <= .75 for key, seconds in game.browser.input.held_log if key == "w")


async def test_gate_round196_one_kmh_after_slow_first_frame_gets_another_bounded_pulse(monkeypatch):
    game = _make_fake_game()
    launch = (.51450677, 1.00580271)
    clear = (.516, .966)
    game.gate_speed_band = "zero"
    clock = 0.
    samples = iter([(launch, 1), ((.515, .981), 6), (clear, 5)])

    async def read(game, *args, **kwargs):
        nonlocal clock
        clock += 2.21
        point, kmh = next(samples)
        game.gate_speed_band = "1-9"
        game.gate_speed_sample = south_gate.SpeedSample(clock, point, .572, "1-9", kmh)
        return point, .572, True

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "gate_post_correction", lambda _: None)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(clear, .572)))
    _, _, crossing, _ = await south_gate._align_and_cross(game, initial_pose=(launch, .572))
    pulses = [duration for key, duration in game.browser.input.held_log if key == "w"]
    assert pulses == [.75, .75]
    assert crossing["throttle_seconds"] == 1.5 and crossing["clearance_position"] == clear


def test_gate_fresh_frame_wait_stays_inside_available_braking_distance():
    moving = south_gate.SpeedSample(1., (.518, .978), 0., "10-19", 10)
    gas, window = south_gate._gate_observation_window(moving, None, .019, 2.21, power=True)
    assert gas == 0. and 0. < window < 1.
    assert .015 * window + .003 + .015 ** 2 / .16 <= .01901


async def test_gate_round196_post_on_slow_frame_stops_and_shifts_to_center_before_adding_gas(monkeypatch):
    game = _make_fake_game()
    launch = ((.51450677, 1.00580271), .572)
    game.gate_speed_band = "zero"
    gestures = []
    centered = ((.5195, launch[0][1]), 0.)
    inside = ((.5195, .966), 0.)

    async def read(game, *args, **kwargs):
        pose = inside if gestures else launch
        game.gate_speed_band = "1-9"
        game.gate_speed_sample = south_gate.SpeedSample(south_gate.time.monotonic(), pose[0], pose[1], "1-9", 1)
        return *pose, True

    async def adjust(game, point, heading, alignment, *, lane_shift):
        assert south_gate.GATE_DOORWAY_CENTER[0] + lane_shift == pytest.approx(.5195)
        assert game.browser.input.held_log == [("w", .75)]
        gestures.append("center")
        return centered

    verify = AsyncMock(side_effect=[1, None])
    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "gate_post_correction", lambda _: 1)
    monkeypatch.setattr(south_gate, "_stopped_post_correction", verify)
    monkeypatch.setattr(south_gate, "_gate_map_fix", AsyncMock(return_value=launch))
    monkeypatch.setattr(south_gate, "_adjust_gate_pose", adjust)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[launch, inside]))
    _, _, receipt, _ = await south_gate._align_and_cross(game, initial_pose=launch)
    assert gestures == ["center"] and receipt["from"] == centered[0]
    assert verify.await_count == 2


@pytest.mark.asyncio
async def test_gate_braking_uses_first_measured_clearance_frame_and_skips_estimates(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "20+"
    center, gate_y = routes.GATE
    inside = (center, gate_y - south_gate.GATE_INSIDE_DEPTH - .001)
    approach, estimate, crossing, clearance, parked = (object() for _ in range(5))
    game.frame.return_value = approach
    readings = {approach: ((center, gate_y + .012), 0., False), estimate: (inside, 14., True),
                crossing: ((center, gate_y - .003), 2., False), clearance: (inside, 359., False),
                parked: (inside, 7., False)}

    async def read(game, previous, *, frame, **_):
        point, yaw, game.gate_pose_estimated = readings[frame]
        game.gate_speed_band = "20+" if frame is approach else "1-9"
        return point, yaw, True

    async def brake(game, key, *, observe_frame):
        assert key == "Space" and not game.browser.input.held_log
        for frame in (estimate, crossing, clearance, parked):
            await observe_frame(frame)

    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(inside, 7.)))
    _, stopped_yaw, receipt, _ = await south_gate._align_and_cross(game, initial_pose=((center, gate_y + .04), 0.))
    assert receipt["whole_car_heading"] == 359. and stopped_yaw == 7.
    assert receipt["speed_band"] == "1-9" and receipt["throttle_seconds"] == 0.
    evidence = [call.kwargs.get("frame") for call in game.capture_evidence.await_args_list]
    assert clearance in evidence and crossing in evidence and estimate not in evidence


@pytest.mark.parametrize("rear_inside", [True, False])
async def test_gate_uses_rear_clearance_position_independently_of_later_parking_fix(monkeypatch, rear_inside):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    y = routes.GATE[1]
    partial = (.519, y - .007)
    clear = (.52123 if rear_inside else .54058, y - .019)
    stopped = (.54058 if rear_inside else .519, y - .031)
    reads = AsyncMock(side_effect=[(partial, 0., True), (clear, .0566, True)])
    monkeypatch.setattr(south_gate, "_read_gate_pose", reads)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(stopped, 359.)))
    monkeypatch.setattr(south_gate, "_can_read_recovery_map", lambda _: False)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    launch = ((.519, y + .016), 0.)
    if rear_inside:
        _, _, receipt, _ = await south_gate._align_and_cross(game, initial_pose=launch)
        assert receipt["clearance_position"] == clear and receipt["whole_car_heading"] == .0566
        assert receipt["to"] == stopped and south_gate._in_doorway(receipt["rear_line_x"])
    else:
        callback = Mock()
        with pytest.raises(TaskError, match="未确认整车通过南门"):
            await south_gate._align_and_cross(game, initial_pose=launch, on_crossing=callback)
        callback.assert_not_called()


async def test_visible_post_correction_must_finish_inside_actual_map_doorway(monkeypatch):
    game = _make_fake_game()
    game.gate_crossing_only = True
    game.gate_map_reads = {"doorway": 1}
    launch = ((.519, routes.GATE[1] + .035), 0.)
    monkeypatch.setattr(south_gate, "_stopped_post_correction", AsyncMock(return_value=1))
    monkeypatch.setattr(south_gate, "_gate_map_fix", AsyncMock(return_value=launch))
    adjust = AsyncMock(return_value=((.540, launch[0][1]), 0.))
    monkeypatch.setattr(south_gate, "_adjust_gate_pose", adjust)
    with pytest.raises(TaskError, match="连续调位后大地图仍未确认车身远离门柱"):
        await south_gate._align_and_cross(game, initial_pose=launch)
    assert adjust.await_count >= 3
    aim_x = south_gate.GATE_DOORWAY_CENTER[0] + adjust.await_args.kwargs["lane_shift"]
    assert launch[0][0] < aim_x < south_gate.GATE_PILLAR_CLEAR_X[1]
    assert not game.browser.input.held_log


async def test_centered_pause_in_the_door_keeps_first_crossing_evidence_and_drives_forward(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "10-19"
    launch = ((.519, routes.GATE[1] + .022), 1.)
    partial = ((.519, routes.GATE[1] - .007), 1.)
    inside = ((.520, routes.GATE[1] - .020), 2.)
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(side_effect=[(*partial, True), (*inside, True)]))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[partial, inside]))
    monkeypatch.setattr(south_gate, "_can_read_recovery_map", lambda _: False)
    monkeypatch.setattr(south_gate, "_entrance_pedal", lambda *_: "brake")
    monkeypatch.setattr(south_gate, "_recover_gate_line", AsyncMock(side_effect=AssertionError("门洞中央直行")))
    _, _, receipt, _ = await south_gate._align_and_cross(game, initial_pose=launch)
    assert receipt["from"] == launch[0] and receipt["speed_band"] == "10-19"
    assert receipt["gate_line_x"] == pytest.approx(.519)
    assert receipt["clearance_position"] == inside[0] and receipt["whole_car_heading"] == 2.


@pytest.mark.asyncio
async def test_wanted_driver_records_hits_and_clears_once_only_under_fire_while_stuck(monkeypatch):
    from pathlib import Path

    import cv2

    pixels = _blank_frame()
    fixture = Path(__file__).parent / "fixtures/overworld_v2/cruiser_under_fire.jpg"
    pixels[475:870, 675:1265] = cv2.resize(load_template(fixture), (590, 395))
    game = _make_fake_game(pixels)
    frame = await game.frame()
    monkeypatch.setattr(vehicle_control, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    assert await vehicle_control.stop_if_driver_in_danger(game, frame, (.48, 1.43))
    assert await vehicle_control.stop_if_driver_in_danger(game, frame, (.48, 1.42))
    assert game.capture_evidence.await_count == 1
    game.browser.input.release.assert_not_awaited()
    assert not await vehicle_control.stop_if_driver_in_danger(
        game, _round_200_damage_frame("clear"), (.48, 1.42), blocked_reason="持续卡住")
    with pytest.raises(TaskError) as failure:
        await vehicle_control.stop_if_driver_in_danger(game, frame, (.48, 1.42), blocked_reason="持续卡住")
    assert failure.value.code == "overworld_v2_driver_danger"
    assert game.capture_evidence.await_args.kwargs["frame"] is frame
    game.browser.input.release.assert_awaited_once()
    clear = AsyncMock(return_value={"wanted_cleared": True, "stars": 0})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(side_effect=failure.value))
    with pytest.raises(TaskError, match="立即消星"):
        await workflow.drive_gate_with_recovery(game)
    await workflow._clear_driver_danger(game, failure.value)
    clear.assert_awaited_once_with(game, from_driver=True, from_wanted_road=True)
    assert failure.value.details["recovery"]["wanted_cleared"]


def test_repeated_stall_on_gate_approach_passes_on_the_other_side():
    obstacle = (.4846, 1.2441)
    after_reverse = (.482, 1.282)
    target = departure.direct_gate_target(after_reverse)
    side, detour = south_gate._recovery_course(after_reverse, 19., target, obstacle, None)
    assert side == "a" and detour[0] < obstacle[0]
    # The tree at (.492, 1.231) was approached from 42°; a short turn toward
    # the original road target sent the car back to the same trunk.
    tree = (.492, 1.231)
    side_tree, around_tree = south_gate._recovery_course((.473, 1.251), 42., (.545, 1.176), tree, None)
    assert side_tree == "d" and around_tree[0] > tree[0] + .045

    side, detour = south_gate._recovery_course(after_reverse, 20., target, obstacle, {"obstacle": (.481, 1.245), "side": side, "cleared": False})
    assert side == "d"
    assert detour[0] > obstacle[0]

    wall = (.565, 1.012)
    _, detour = south_gate._recovery_course((.565, 1.059), 20., routes.GATE, wall, {"obstacle": wall, "side": "d", "cleared": False})
    assert detour is None


@pytest.mark.asyncio
async def test_approach_tracks_the_corridor_until_the_gate_straight(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    launch = (.4366011617, 1.7040851888)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (launch, 3.1))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=[
        ((.397, 1.398), 355., True), ((.512, 1.026), 0., True),
    ]))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=((.512, 1.026), 0.)))
    crossing = {"to": routes.INNER_FORK, "position_source": "minimap"}
    monkeypatch.setattr(south_gate, "_align_and_cross", AsyncMock(return_value=(routes.INNER_FORK, 0., crossing, [])))
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["fixes"][0]["target"] == departure.approach_target(launch)
    assert result["fixes"][0]["steer"] == "a"
    south_gate.vehicle_map_fix.assert_awaited_with(game)
    assert south_gate._align_and_cross.await_args.kwargs["initial_pose"] == ((.512, 1.026), 0.)


@pytest.mark.asyncio
async def test_lateral_minimap_jump_keeps_northbound_obstacle_corridor(monkeypatch):
    game = _make_fake_game()
    # Already on the northbound dirt segment. A later fix lands close enough
    # to the pavement for its independent route chooser to request a U-turn.
    start = (.2759, 1.495)
    ambiguous = (.331, 1.498)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 5.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=[
        (ambiguous, 10., True), TaskError("end_probe", "记录两次选线"),
    ]))
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: False)
    targets = Mock(wraps=departure.approach_target)
    monkeypatch.setattr(south_gate, "approach_target", targets)
    with pytest.raises(TaskError, match="记录两次选线"):
        await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert [c.args[0] for c in targets.call_args_list] == [start, ambiguous]
    for point in (start, ambiguous):
        target = departure.approach_target(point)
        assert target[1] < point[1] and target[0] < departure.TOWER_STOP[0]


def test_northeast_bridge_approach_steers_back_into_forward_lane():
    start, corner, approach = routes.build_route()[4].points[:3]
    car = (.854, .264)
    aim = driving.lane_aim(car, start, corner, outgoing=approach, heading=162.)

    assert routes.segment_progress(aim, corner, approach)["deviation"] < .001
    assert aim[1] > car[1]


@pytest.mark.asyncio
async def test_large_repeat_hits_only_trigger_protection_at_low_speed(monkeypatch):
    game = _make_fake_game()
    game.gate_crossing_only = True
    frame = await game.frame()
    road_speed = ["20+"]
    clock = [5.]
    monkeypatch.setattr(vehicle_control, "time", SimpleNamespace(monotonic=lambda: clock[0], time_ns=lambda: 0))
    monkeypatch.setattr(vehicle_control, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    monkeypatch.setattr(vehicle_control, "large_cruiser_hit", lambda _: True)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: road_speed[0])
    for at in (5., 5.3, 9.):
        clock[0] = at
        assert await vehicle_control.stop_if_driver_in_danger(game, frame, (.619, 1.080))
    assert len(game.gate_large_impacts) == 2
    game.browser.input.release.assert_not_awaited()
    clock[0], road_speed[0] = 11., "1-9"
    with pytest.raises(TaskError) as failure:
        await vehicle_control.stop_if_driver_in_danger(game, frame, (.617, 1.079))
    assert failure.value.code == "overworld_v2_driver_danger"
    game.browser.input.release.assert_awaited_once()


def test_gate_map_span_requires_two_maps_across_both_lines_and_northbound_motion():
    start = {"position": (.5227, .9855), "heading": 0., "map_evidence": "line.png"}
    end = {"position": (.5222, .9603), "heading": 358., "map_evidence": "inside.png"}
    span = south_gate._map_crossing_span(start, end)
    assert span["course"] == pytest.approx(358.86, abs=.02)
    assert (span["start"], span["end"]) == (start, end)
    for change in ({"map_evidence": None}, {"position": (.5222, .975)},
                   {"heading": 353.}, {"position": (.530, .9603)}):
        assert south_gate._map_crossing_span(start, {**end, **change}) is None
    assert south_gate._map_crossing_span(end, end) is None


@pytest.mark.parametrize(("point", "heading"), [((.619, 1.080), 337.1), ((.419, 1.080), 22.9)])
def test_off_axis_car_can_back_then_rejoin_either_side_of_gate(point, heading):
    for pulse in range(12):
        if abs(point[0] - routes.GATE[0]) <= .005 and south_gate._has_gate_line(point, heading):
            return
        step, turn = south_gate._axis_move(point, heading, 1000., -1 if pulse == 0 else None)
        if pulse == 0:
            assert step < 0
        delta = step * turn * 1000.
        middle = math.radians(heading + delta / 2.)
        point = point[0] + step * math.sin(middle), point[1] - step * math.cos(middle)
        heading = (heading + delta) % 360.
        assert point[1] >= routes.GATE[1] + .025
    pytest.fail("The car did not acquire a north-facing line through the doorway")


def test_southeast_bridge_turn_starts_before_the_edge_of_the_road():
    road = routes.build_route()[5]
    start, bend, mouth = road.points[-3:]
    car = (.868, .682)
    aim = driving.lane_aim(car, start, bend, outgoing=mouth, lookahead=.034)

    assert routes.segment_progress(aim, bend, mouth)["t_raw"] > 0
    assert routes.bearing_deg(car, aim) > routes.bearing_deg(car, bend)


@pytest.mark.asyncio
async def test_patrol_keeps_forward_progress_after_a_downhill_pose_gap(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    points = ((.12, .77), (.12, .75), (.12, .71), (.12, .66))
    leg = routes.RouteLeg(1, "坡顶", "坡底", "road", points,
                          routes.build_route()[0].speed_profile)
    after_gap = ((.126, .69), 4., True)
    poses = AsyncMock(side_effect=[after_gap, after_gap, (points[-1], 0., True)])

    result = await driving.cruise_leg(game, leg, pose_reader=poses)

    assert result.completed and result.pulses == 0
    assert not game.browser.input.held_log


@pytest.mark.asyncio
async def test_west_bend_rejoins_the_forward_lane_after_overshooting_the_waypoint(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[6:9])
    shoulder = (.385, .753)
    readings = AsyncMock(side_effect=[(shoulder, 308., True), (shoulder, 308., True), (leg.end, 293., True)])
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    result = await driving.cruise_leg(game, leg, pose_reader=readings)

    assert result.completed and result.pulses == 1
    power.assert_awaited_once_with(game, "w", .12, steer="a")
    assert "s" not in game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize(("index", "first_waypoint", "entry", "end", "markers", "gas"), [
    (5, 2, routes.NORTHEAST_BRIDGE_ENTRY, routes.NORTHEAST_BRIDGE_EXIT,
     ["东北斜桥入口", "东北斜桥驶出"], [.55, .55, .55, .55]),
    (7, 1, routes.SOUTHEAST_BRIDGE_ENTRY, routes.SOUTHEAST_BRIDGE_EXIT,
     ["东南桥东端入口", "东南桥西端驶出"], [.80, .55, .55, .55, .55]),
])
async def test_bridge_uses_only_forward_input_once_aligned(monkeypatch, index, first_waypoint, entry, end, markers, gas):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[index - 1]
    heading = routes.bearing_deg(entry, end)
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    def on_axis(factor):
        return tuple(a + (b - a) * factor for a, b in zip(entry, end))

    checkpoints = [-.18, .0, .20, .50, .64, .84, .90]
    if index == 7:
        checkpoints.append(.95)
    positions = [on_axis(t) for t in (*checkpoints, 1.)]
    pose = AsyncMock(side_effect=[(positions[0], heading, True)]
                     + [(position, heading + 3., True) for position in positions[1:]])
    result = await driving.cruise_leg(game, leg, first_waypoint=first_waypoint,
                                     start_position=on_axis(-.18), pose_reader=pose)

    assert result.completed and result.position == end
    assert [event["name"] for event in result.bridge_events] == markers
    assert power.await_args_list == [call(game, "w", seconds) for seconds in gas]
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize(("index", "waypoint", "position", "heading", "code"), [
    (5, 1, (.8515311, .3150258), 177.99, "overworld_v2_ne_bridge_line"),
    (5, 3, (.8680, .3217), 122., "overworld_v2_ne_bridge_line"),
    (7, 1, (.8094, .6838), 280., "overworld_v2_se_bridge_line"),
    (7, 2, (.760, .719), 252., "overworld_v2_se_bridge_line"),
])
async def test_bridge_deviation_stops_before_sending_steering_or_throttle(monkeypatch, index, waypoint, position, heading, code):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    pose = AsyncMock(return_value=(position, heading, True))
    brake = AsyncMock()
    power = AsyncMock()
    monkeypatch.setattr(driving, "_brake_to_rest", brake)
    monkeypatch.setattr(driving, "_patrol_power", power)

    with pytest.raises(TaskError) as error:
        await driving.cruise_leg(game, routes.build_route()[index - 1], first_waypoint=waypoint,
                                 start_position=position, pose_reader=pose)

    assert error.value.code == code
    brake.assert_awaited_once_with(game, "Space")
    power.assert_not_awaited()
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
async def test_east_bank_hands_off_to_bridge_before_chasing_the_last_waypoint(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[5]
    position = (.850, .695)
    pose = AsyncMock(return_value=(position, 283., True))
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, first_waypoint=8, start_position=position, pose_reader=pose)

    assert result.completed and result.position == position
    power.assert_not_awaited()
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
async def test_southeast_bridge_backs_and_steers_forward_on_the_east_apron(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[6]
    approach = replace(leg, points=leg.points[:2])
    entry, end = routes.SOUTHEAST_BRIDGE_ENTRY, routes.SOUTHEAST_BRIDGE_EXIT
    heading = routes.bearing_deg(entry, end)
    position = (.837, .696)
    pose = AsyncMock(side_effect=[(position, 283., True), ((.856, .708), 292., True),
                                 ((.849, .7133), heading, True), (entry, heading, True)])
    reverse, power = AsyncMock(), AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, approach, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["reverse_sec"] == 2.
    assert reverse.await_args.kwargs["steer_while_reversing"]
    assert power.await_args_list == [call(game, "w", .40, steer="a"), call(game, "w", .80)]


@pytest.mark.asyncio
async def test_central_south_turn_short_backs_from_the_west_shoulder(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[7]
    position = (.4357, .8046)
    pose = AsyncMock(side_effect=[(position, 297., True)] + [(p, 10., True) for p in leg.points[9:]])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, first_waypoint=9, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] > 65.
    assert reverse.await_args.kwargs["reverse_sec"] == 2.


@pytest.mark.asyncio
@pytest.mark.parametrize(("index", "waypoint", "position", "heading", "direction", "seconds"), [
    (9, 5, (.4702, .6497), 32., 1, 2.),
    (9, 5, (.4910, .6605), 77.7, -1, 1.35),
    (10, 1, (.6215, .6251), 63., -1, 2.),
])
async def test_east_row_short_backs_to_clear_the_roadside_obstacle(monkeypatch, index, waypoint,
                                                                position, heading, direction, seconds):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[index - 1]
    pose = AsyncMock(side_effect=[(position, heading, True)] + [(p, 80., True) for p in leg.points[waypoint:]])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, first_waypoint=waypoint, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] * direction > 12.
    assert reverse.await_args.kwargs["reverse_sec"] == seconds


@pytest.mark.asyncio
async def test_west_row_changes_reverse_steering_when_the_shoulder_blocks_movement(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[11]
    position = (.4306, .3821)
    pose = AsyncMock(side_effect=[(position, 312., True)] * 2 + [((.4385, .3867), 320., True)]
                     + [(p, 192., True) for p in leg.points[1:]])
    reverse, power = AsyncMock(), AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 2
    first, second = [entry.kwargs for entry in reverse.await_args_list]
    assert first["turn_error"] < 0 < second["turn_error"]
    assert first["reverse_sec"] == second["reverse_sec"] == 2.
    power.assert_awaited_once_with(game, "w", .80, steer="a")


@pytest.mark.asyncio
async def test_inner_ramp_uses_an_aligned_run_up_with_the_patrol_speed_limit(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    foot, slope = routes.COURTYARD_RAMP_FOOT, routes.COURTYARD_RAMP_SLOPE
    leg = replace(routes.build_route()[12], points=(foot, slope))
    heading = routes.bearing_deg(foot, slope)
    pose = AsyncMock(side_effect=[(foot, heading, True), (slope, heading, True)])
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, start_position=foot, pose_reader=pose)

    assert result.completed
    power.assert_awaited_once_with(game, "w", .85, steer=None)


@pytest.mark.asyncio
async def test_aligned_ramp_crest_can_reach_twenty_and_brakes_before_the_next_turn(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    slope, crest = routes.COURTYARD_RAMP_SLOPE, routes.COURTYARD_RAMP
    leg = replace(routes.build_route()[12], points=(slope, crest))
    heading = routes.bearing_deg(slope, crest)
    pose = AsyncMock(side_effect=[(slope, heading, True), (crest, heading, True)])
    power, brake = AsyncMock(), AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)

    result = await driving.cruise_leg(game, leg, start_position=slope, pose_reader=pose)

    assert result.completed
    power.assert_awaited_once_with(game, "w", 1.85, steer=None, steer_seconds=.64, brake_bands=("20+",))
    brake.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_northeast_bridge_approach_backs_to_turn_before_entering_the_deck(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[4]
    approach = replace(leg, points=leg.points[:2])
    position = (.8399130, .2251191)
    pose = AsyncMock(side_effect=[(position, 98.4, True), (approach.end, 153., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, approach, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] > 65.
    assert reverse.await_args.kwargs["reverse_sec"] == 2.
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize(("position", "heading", "reverse_seconds"), [
    ((.7141537, .2811155), 84.35, 1.25),
    ((.7278143, .2960269), 110.11, 1.85),
])
async def test_shallow_water_bank_allows_one_short_reverse_to_turn_away_from_the_water(
    monkeypatch, position, heading, reverse_seconds,
):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[3]
    pose = AsyncMock(side_effect=[(position, heading, True), (leg.points[2], 40., True),
                                  (leg.points[3], 86., True), (leg.end, 64., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, first_waypoint=2, start_position=position, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] < -65.
    assert reverse.await_args.kwargs["reverse_sec"] == reverse_seconds


@pytest.mark.asyncio
async def test_shallow_water_exit_rejoins_the_dry_bank_from_a_verified_forward_position(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[3]
    exit_position = (.7340679, .246)
    pose = AsyncMock(side_effect=[(exit_position, 81., True), (leg.points[3], 85., True), (leg.end, 60., True)])
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, first_waypoint=2, start_position=exit_position, pose_reader=pose)

    assert result.completed and result.pulses == 0
    power.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("position", "heading"), [((.807, .232), 87.), ((.810, .236), 48.)])
async def test_inner_bank_accepts_a_forward_bridge_approach_after_passing_the_turn(monkeypatch, position, heading):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.build_route()[3]
    pose = AsyncMock(return_value=(position, heading, True))
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, first_waypoint=len(leg.points) - 1, start_position=position,
                                      pose_reader=pose, stop_at_end=True, outgoing_point=routes.NORTHEAST_BRIDGE_APPROACH)

    assert result.completed and result.position == position and result.pulses == 0
    power.assert_not_awaited()


@pytest.mark.asyncio
async def test_southeast_bridge_can_retreat_straight_to_the_apron_without_steering(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    bridge = routes.build_route()[6]
    leg = replace(bridge, points=bridge.points[:2])
    point = (.7951896, .7090348)
    heading = routes.bearing_deg(routes.SOUTHEAST_BRIDGE_ENTRY, routes.SOUTHEAST_BRIDGE_EXIT)
    pose = AsyncMock(side_effect=[(point, 275.906, True), (leg.end, heading, True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, start_position=point, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    reverse.assert_awaited_once_with(game, 1, reverse_sec=2.)
    assert not game.browser.input.key_downs


@pytest.mark.asyncio
async def test_west_sign_tries_a_straight_retreat_if_steered_reverse_does_not_move(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    west = routes.build_route()[1]
    leg = replace(west, points=west.points[1:3])
    point = (.288, .645)
    pose = AsyncMock(side_effect=[(point, 53., True)] * 2 + [(leg.end, 335., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, start_position=point, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 2
    first, second = [entry.kwargs for entry in reverse.await_args_list]
    assert first["turn_error"] < -30. and first["steer_while_reversing"]
    assert second == {"turn_error": 0., "reverse_sec": 2., "steer_while_reversing": False}


@pytest.mark.asyncio
async def test_northwest_shoulder_backs_toward_the_road_before_turning_east(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    north = routes.build_route()[2]
    leg = replace(north, points=north.points[:2])
    point = (.38777, .25659)
    pose = AsyncMock(side_effect=[(point, 82.9, True), (leg.end, 85., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, start_position=point, pose_reader=pose)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] >= 42.
    assert reverse.await_args.kwargs["reverse_sec"] == 1.65


@pytest.mark.asyncio
async def test_west_handoff_takes_the_forward_branch_instead_of_turning_back(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    first, second = routes.build_route()[:2]
    position = (.3239538, .7153727)
    pose = AsyncMock(return_value=(position, 302.4, True))

    result = await driving.cruise_leg(game, first, first_waypoint=len(first.points) - 1,
                                      start_position=position, pose_reader=pose, stop_at_end=True,
                                      outgoing_point=second.points[1])

    assert result.completed and result.position == position
    assert result.pulses == 0 and not game.browser.input.key_downs


@pytest.mark.asyncio
@pytest.mark.parametrize(("leg_index", "section", "ahead", "skipped"), [
    (2, slice(1, 5), ((.246607, .562092), 358., True), 2),
    (2, slice(3, 6), ((.275, .430), 13., True), 1),
    (3, slice(4, 7), ((.573891, .239969), 104., True), 1),
])
async def test_patrol_resumes_on_the_narrow_lane_after_passing_close_waypoints(monkeypatch, leg_index, section, ahead, skipped):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    original = routes.build_route()[leg_index - 1]
    leg = replace(original, points=original.points[section])
    readings = AsyncMock(side_effect=[ahead] * (skipped + 1) + [(leg.end, 333., True)])
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    result = await driving.cruise_leg(game, leg, pose_reader=readings)

    assert result.completed and result.pulses == 1
    assert "s" not in game.browser.input.key_downs


@pytest.mark.asyncio
async def test_patrol_does_not_drive_a_u_turn_from_the_wrong_side_of_the_road():
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    leg = routes.RouteLeg(2, "起点", "终点", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    pose = AsyncMock(return_value=((.525, .65), 180., True))

    with pytest.raises(TaskError) as error:
        await driving.cruise_leg(game, leg, pose_reader=pose)

    assert error.value.code == "overworld_v2_road_deviation"
    assert error.value.details["state"]["deviation"] == pytest.approx(.025)
    assert not game.browser.input.key_downs
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("movement", [0, .018])
async def test_patrol_only_reopens_the_map_after_renewed_pose_loss_and_movement(monkeypatch, movement):
    game = _make_fake_game()
    leg = routes.build_route()[2]
    game.patrol_last_map_recovery = leg.start
    read_pose = AsyncMock(return_value=(None, None, True))
    brake = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", read_pose)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)

    start = leg.start[0] + movement, leg.start[1]
    with pytest.raises(TaskError) as error:
        await driving.cruise_leg(game, leg, start_position=start)

    assert error.value.code == "overworld_v2_position_unknown"
    assert sum(sample.kwargs["map_fallback"] for sample in read_pose.await_args_list) == (1 if movement else 0)
    brake.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_patrol_brakes_then_rechecks_the_map_when_heading_changes_during_pose_loss(monkeypatch):
    game = _make_fake_game()
    leg = routes.RouteLeg(2, "起点", "终点", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    game.patrol_last_map_recovery = leg.start
    game.gate_speed_band = "1-9"
    read_pose = AsyncMock(side_effect=[(None, 42., True)] * 5 + [(leg.end, 0., True)])

    async def brake_to_zero(*_):
        game.gate_speed_band = "zero"

    brake = AsyncMock(side_effect=brake_to_zero)
    monkeypatch.setattr(driving, "read_vehicle_pose", read_pose)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)

    result = await driving.cruise_leg(game, leg, initial_heading=0.)

    assert result.completed and result.pulses == 0
    assert [sample.kwargs["map_fallback"] for sample in read_pose.await_args_list] == [False] * 5 + [True]
    brake.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_aligned_straight_keeps_coasting_through_two_missed_minimap_reads(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    leg = routes.RouteLeg(2, "起点", "终点", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    read = AsyncMock(side_effect=[(None, 0., True), (None, 0., True), (leg.end, 0., True)])
    brake = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)

    result = await driving.cruise_leg(game, leg, initial_heading=0.)

    assert result.completed and result.pulses == 0
    brake.assert_not_awaited()
    assert not any(sample.kwargs["map_fallback"] for sample in read.await_args_list)


@pytest.mark.asyncio
async def test_cruiser_ignores_an_opposite_arrow_while_measured_motion_is_forward(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    leg = routes.RouteLeg(2, "直道入口", "直道出口", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    pose = AsyncMock(side_effect=[((.5, .693), 177., True), (leg.end, 0., True)])
    pulse = AsyncMock()
    monkeypatch.setattr(driving, "pulse_throttle", pulse)

    result = await driving.cruise_leg(game, leg, initial_heading=0., pose_reader=pose)

    assert result.completed and result.pulses == 1
    assert not game.browser.input.key_downs
    assert pulse.await_args.kwargs["steer_key"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("heading,pulse_count", [(0., 1), (16., 0), (None, 0)])
async def test_recent_straight_fix_allows_one_crawl_pulse_during_pose_gap(monkeypatch, heading, pulse_count):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    leg = routes.RouteLeg(2, "起点", "终点", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    read = AsyncMock(side_effect=[(leg.start, 0., True), (None, heading, True), (None, heading, True), (leg.end, 0., True)])
    pulse = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    monkeypatch.setattr(driving, "pulse_throttle", pulse)
    monkeypatch.setattr(driving, "_roll_straight", AsyncMock(return_value=1))

    result = await driving.cruise_leg(game, leg, initial_heading=0.)

    assert result.completed and result.pulses == 1 + pulse_count
    assert pulse.await_count == pulse_count
    assert not any(sample.kwargs["map_fallback"] for sample in read.await_args_list)


@pytest.mark.asyncio
async def test_west_straight_does_not_open_map_on_first_stale_pose_while_rolling(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    profile = routes.build_route()[1].speed_profile
    leg = routes.RouteLeg(2, "直路入口", "直路出口", "road", ((.5, .7), (.5, .6)), profile)
    position = (.520, .680)
    read = AsyncMock(side_effect=[(position, 0., True)] * driving.ROLLING_STUCK_WINDOW + [(leg.end, 0., True)])
    locate = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    monkeypatch.setattr(driving, "relocalize_patrol", locate)
    monkeypatch.setattr(driving, "pulse_throttle", AsyncMock())

    result = await driving.cruise_leg(game, leg, start_position=position, initial_heading=0.)

    assert result.completed
    locate.assert_not_awaited()


@pytest.mark.asyncio
async def test_west_straight_restarts_from_recent_map_fix_when_the_minimap_misses(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    game.patrol_last_pose_at = driving.time.monotonic()
    connector = routes.build_route()[1]
    leg = replace(connector, points=connector.points[:5])
    position = (.2631842, .6046973)
    read = AsyncMock(side_effect=[(None, 347., True)] * 5 + [(leg.points[3], 347., True), (leg.end, 0., True)])
    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    power = AsyncMock()
    monkeypatch.setattr(driving, "_patrol_power", power)

    result = await driving.cruise_leg(game, leg, first_waypoint=3, start_position=position, initial_heading=347.)

    assert result.completed and result.pulses == 1
    power.assert_awaited_once_with(game, "w", .50)
    assert all(not call.kwargs["map_fallback"] for call in read.await_args_list)


@pytest.mark.asyncio
async def test_repeated_rolling_minimap_pixels_do_not_immediately_trigger_recovery(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    leg = routes.RouteLeg(2, "起点", "终点", "road", ((.5, .7), (.5, .6)), routes.build_route()[0].speed_profile)
    read = AsyncMock(side_effect=[(leg.start, 0., True)] * 6 + [(leg.end, 0., True)])
    reverse = AsyncMock()
    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    monkeypatch.setattr(driving, "_roll_straight", AsyncMock(return_value=1))
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)

    result = await driving.cruise_leg(game, leg, initial_heading=0.)

    assert result.completed and result.stuck_recoveries == 0
    reverse.assert_not_awaited()


@pytest.mark.asyncio
async def test_creeping_along_the_road_retains_its_progress_budget(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    road = routes.build_route()[0]
    target = (.5, .5)
    start = (.5, .6)
    leg = routes.RouteLeg(1, "起点", "终点", "road", (start, target), road.speed_profile)
    positions = iter((.60, .59, .58, .57, .56, .55, .54, .53, .52, .51))

    async def pose(_game, *, last_position=None):
        return (.5, next(positions)), 0., True

    result = await driving.cruise_leg(_make_fake_game(), leg, max_pulses_per_waypoint=2, pose_reader=pose)
    assert result.completed and result.pulses > 2


@pytest.mark.asyncio
async def test_patrol_cannot_skip_a_missed_turn_when_pulse_budget_expires(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    leg = routes.build_route()[0]
    assert driving.ARRIVAL_RADIUS < routes.distance(leg.start, leg.points[1]) < 2 * driving.ARRIVAL_RADIUS
    pose = AsyncMock(return_value=(leg.start, 0., True))
    with pytest.raises(TaskError) as failure:
        await driving.cruise_leg(_make_fake_game(), leg, max_pulses_per_waypoint=1, pose_reader=pose)
    assert failure.value.code == "overworld_v2_waypoint_timeout"
    assert failure.value.details["waypoint_index"] == 1


@pytest.mark.asyncio
async def test_cruise_aborts_when_vehicle_hud_lost(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    leg = routes.build_route()[0]

    async def no_vehicle_pose(_game, *, last_position=None):
        return leg.start, 0.0, False

    with pytest.raises(TaskError) as exc_info:
        await driving.cruise_leg(game, leg, pose_reader=no_vehicle_pose)
    assert exc_info.value.code == "overworld_v2_not_in_vehicle"
    game.browser.input.release.assert_awaited()
    game.capture_evidence.assert_awaited()


@pytest.mark.asyncio
async def test_patrol_stall_resumes_forward_without_reverse(monkeypatch):
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    leg = routes.build_route()[0]
    sub_leg = routes.RouteLeg(
        index=1,
        from_name="南门",
        to_name="测试点",
        terrain="road",
        points=(leg.start, leg.points[1]),
        speed_profile=leg.speed_profile,
    )

    # First 5 samples stall at leg.start, then advance cleanly to leg.points[1].
    sequence = [
        (leg.start, 0.0, True),
        (leg.start, 0.0, True),
        (leg.start, 0.0, True),
        (leg.start, 0.0, True),
        (leg.start, 0.0, True),
        (leg.points[1], 0.0, True),
    ]
    calls = 0

    async def fake_pose(_game, *, last_position=None):
        nonlocal calls
        item = sequence[min(calls, len(sequence) - 1)]
        calls += 1
        return item

    result = await driving.cruise_leg(game, sub_leg, max_stuck_retries=3, pose_reader=fake_pose)
    assert result.completed
    assert result.stuck_recoveries == 1
    assert "w" in game.browser.input.key_downs
    assert "s" not in game.browser.input.key_downs
    assert all(key != "s" for key, _ in game.browser.input.held_log)
    assert not game.browser.input.moves


@pytest.mark.asyncio
@pytest.mark.parametrize("leg_index,reverse_sec", [(1, .15), (2, .45)])
@pytest.mark.parametrize("speed", ["zero", "1-9"])
async def test_rock_stuck_exceeding_retries_aborts_safely_with_evidence(monkeypatch, leg_index, reverse_sec, speed):
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    wait_with_limit = AsyncMock(wraps=driving._patrol_speed_wait)
    monkeypatch.setattr(driving, "_patrol_speed_wait", wait_with_limit)
    game = _make_fake_game()
    game.gate_speed_band = speed
    leg = routes.build_route()[0]
    sub_leg = routes.RouteLeg(
        index=leg_index,
        from_name="南门",
        to_name="卡石点",
        terrain="road",
        points=(leg.start, leg.points[1]),
        speed_profile=leg.speed_profile,
    )

    async def stuck_pose(_game, *, last_position=None):
        return leg.start, 0., True

    with pytest.raises(TaskError) as exc_info:
        await driving.cruise_leg(game, sub_leg, max_stuck_retries=2, pose_reader=stuck_pose)
    assert exc_info.value.code == "overworld_v2_route_blocked"
    assert exc_info.value.details["leg_index"] == leg_index
    assert exc_info.value.details["terrain"] == "road"
    assert exc_info.value.details["evidence"] == "evidence.png"
    assert game.browser.input.release.await_count >= 2
    assert game.browser.input.key_downs.count("s") == 1
    assert game.browser.input.key_ups.count("s") == 1
    reverse_waits = [call(game, reverse_sec - reverse_sec * .4), call(game, reverse_sec * .4)]
    waits = wait_with_limit.await_args_list
    assert any(waits[i:i + 2] == reverse_waits for i in range(len(waits) - 1))
    game.capture_evidence.assert_awaited()


# ---------------------------------------------------------------------------
# 4. Workflow tests (flag popup, 10am sync, wanted methods, knockback/death, F1 clear, full run)
# ---------------------------------------------------------------------------



@pytest.mark.asyncio
@pytest.mark.parametrize("on_foot", [True, False])
async def test_camp_reuses_v1_parking_and_requires_foot_hud(monkeypatch, on_foot):
    order = []
    for name in ("track_ground", "mount", "autodrive", "untrack_ground"):
        monkeypatch.setattr(workflow, name, AsyncMock(side_effect=lambda *a, n=name, **kw: order.append(n)))
    monkeypatch.setattr(workflow, "field_hud", lambda image: on_foot)
    game = _make_fake_game()
    if on_foot:
        assert (await workflow.stage_flag_and_camp(game))["evidence"]
    else:
        with pytest.raises(TaskError, match="下车"):
            await workflow.stage_flag_and_camp(game)
    assert order == ["track_ground", "mount", "autodrive"] + (["untrack_ground"] if on_foot else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(("previous_reads", "phase", "source"), [
    ({"entry": 1}, "road", "road_relocated"),
    ({"entry": 1, "recovery": 1, "alignment": 2}, "road", "road_relocated"),
])
async def test_far_road_reopens_map_after_stopped_minimap_fails(monkeypatch, previous_reads, phase, source):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_map_phase = "driving"
    game.gate_map_reads = previous_reads.copy()
    game.vehicle_map_opens = sum(previous_reads.values())
    position = (.242565, 1.676957)
    actual = ((.331, 1.704), 118.)
    brake = AsyncMock()
    fallback = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(return_value=(None, 200., True)))
    monkeypatch.setattr(south_gate, "_recover_stopped_road_pose", fallback)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: True)

    def zoomed_fix(frame):
        assert "w" in game.browser.input.key_ups
        brake.assert_awaited_once_with(game, "Space")
        fallback.assert_awaited_once_with(game, position)
        assert game.gate_map_phase == "road"
        return actual[0], math.radians(actual[1])

    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix", zoomed_fix)
    assert await south_gate._gate_road_pose(game, position) == (actual[0], pytest.approx(actual[1]), True)
    assert game.gate_pose_relocated and game.gate_speed_band == "zero" and game.gate_pose_source == source
    assert game.gate_map_reads == {**previous_reads, phase: previous_reads.get(phase, 0) + 1}
    assert game.vehicle_map_opens == sum(previous_reads.values()) + 1
    assert game.gate_map_phase == "driving" and game.gate_road_motion[:2] == (actual[0], pytest.approx(actual[1]))
    assert [call.args[0] for call in game.press.await_args_list] == ["m", "Escape"]
    assert game.last_parked_world_map[1] == actual[0]
    assert game.last_parked_world_map[2] is game.frame.return_value


@pytest.mark.asyncio
async def test_gate_recovers_far_road_position_with_the_road_map(monkeypatch):
    game = _make_fake_game()
    game.gate_map_reads = {}
    previous = (.242565, 1.676957)
    actual = (.331, 1.704), 118.
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(return_value=(None, 118., True)))
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    async def first_map(game):
        brake.assert_awaited_once_with(game, "Space")
        assert game.gate_map_phase == "road" and not game.gate_map_reads
        game.gate_map_reads["road"] = 1
        return actual

    locate = AsyncMock(side_effect=first_map)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)

    assert await south_gate._gate_road_pose(game, previous) == (*actual, True)
    locate.assert_awaited_once_with(game)
    assert game.gate_map_anchored and not game.gate_entry_anchored and not game.gate_motion_only
    assert game.gate_pose_relocated and game.gate_speed_band == "zero"
    assert game.gate_map_reads == {"road": 1} and game.gate_map_phase == "driving"


@pytest.mark.asyncio
async def test_gate_recovers_far_road_with_two_stopped_minimap_fixes_after_entry_map(monkeypatch):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_map_phase = "driving"
    game.gate_map_reads = {"entry": 1}
    previous = (.538, 1.375)
    actual = (.54, 1.341)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(return_value=(None, 118., True)))
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "arrow", lambda *_: 0.)
    monkeypatch.setattr(south_gate, "vehicle_landmark_fix", lambda _: None)
    road = Mock(side_effect=[(.545, 1.342), actual])
    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", road)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    assert await south_gate._gate_road_pose(game, previous) == (actual, 0., True)
    assert game.gate_pose_relocated and game.gate_road_motion[0] == actual
    assert road.call_count == 2
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("notice", "code", "status"), [
    ("账号已在其他设备登陆，此客户端被强制下线", "account_in_use", "waiting_login"),
    ("此客户端被强制下线", "overworld_v2_driver_hud_lost", "failed"),
])
async def test_lost_gate_driver_hud_classifies_complete_forced_logout_notice(monkeypatch, notice, code, status):
    game = _make_fake_game()
    pose = AsyncMock(return_value=(None, None, False))
    monkeypatch.setattr(south_gate, "read_vehicle_pose", pose)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    async def read_notice(region):
        game.browser.input.release.assert_awaited()
        assert region == south_gate.NOTICE_REGION
        return [TextHit(notice, .99, .5, .5, .33, .03)]

    game.texts.side_effect = read_notice
    with pytest.raises(TaskError) as error:
        await south_gate._gate_road_pose(game, (.258, 1.581))

    assert (error.value.code, error.value.status) == (code, status)
    assert pose.await_count == 4
    game.texts.assert_awaited_once_with(south_gate.NOTICE_REGION)
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()
    if code == "account_in_use":
        game.capture_evidence.assert_not_awaited()
    else:
        assert error.value.details["position"] == [.258, 1.581]
        game.capture_evidence.assert_awaited()


@pytest.mark.asyncio
async def test_brief_loss_of_position_keeps_throttle_without_opening_map(monkeypatch):
    game = _make_fake_game()
    game.gate_last_fix_at = south_gate.time.monotonic()
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(None, 351., True)))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock())
    assert await south_gate._gate_road_pose(game, (.52, 1.08)) == ((.52, 1.08), 351., True)
    assert game.gate_pose_estimated
    south_gate.vehicle_map_fix.assert_not_awaited()
    assert not game.browser.input.key_ups


@pytest.mark.asyncio
async def test_gate_icon_overlap_allows_time_to_clear_without_reopening_map(monkeypatch):
    game = _make_fake_game()
    game.gate_last_fix_at = south_gate.time.monotonic() - 4.5
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(None, 354., True)))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock())

    assert await south_gate._gate_road_pose(game, (.53, 1.043)) == ((.53, 1.043), 354., True)
    assert game.gate_pose_estimated
    south_gate.vehicle_map_fix.assert_not_awaited()


@pytest.mark.asyncio
async def test_time_10am_sync(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    game.wait_text.return_value = TextHit("时间系统", .99, .930, .631, .06, .03)
    game.texts = AsyncMock(return_value=[TextHit("06:00 > 10:00", 0.95, 0.50, 0.44, 0.12, 0.03)])

    async def fake_find(label, region=None, **kwargs):
        if label == "确认":
            return TextHit("确认", 0.96, 0.85, 0.90, 0.08, 0.03)
        return None

    game.find = AsyncMock(side_effect=fake_find)
    result = await workflow.stage_set_camp_time(game, target_hour=10)
    assert result["confirmed"] is True
    assert result["observed_time"] == [10, 0]
    game.phone.assert_awaited_once()
    assert game.tap.await_args_list[0].args == pytest.approx((.930, .571))
    game.tap.assert_awaited_with(.85, .90, settle=1.0)
    game.click_text.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["对话", "配合调查", "驾驶", "夜鸮队长"])
async def test_free_start_requires_specific_feiniao_before_first_attack(monkeypatch, text):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    game.texts.return_value = [TextHit(text, .98, .62, .55, .06, .03)]
    with pytest.raises(TaskError) as exc:
        await workflow.stage_trigger_wanted(game, from_parking=False)
    assert exc.value.code == "overworld_v2_npc_interact_missing"
    assert tuple(game.browser.input.held_log) == ()
    game.texts.assert_awaited_once()
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("lose_target", [False, True])
async def test_continuous_jump_corrects_drift_until_star(monkeypatch, lose_target):
    from cloud_nte.game.combat import basic_attack, combat_capture
    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    attack = AsyncMock()
    monkeypatch.setattr(basic_attack, "basic_attack", attack)
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=lambda _: _blank_frame(300,330))),
                             close=AsyncMock(), set_extra_regions=lambda *a, **kw: None)
    monkeypatch.setattr(combat_capture, "VideoTileSource", lambda *a, **kw: source)
    monkeypatch.setattr(workflow, "wanted_from_corner", lambda _: SimpleNamespace(
        stars=1, active=attack.await_count >= 2))
    monkeypatch.setattr(workflow, "melee_offset", lambda *a: (20, 0) if lose_target else None)
    monkeypatch.setattr(workflow, "road_geometry", lambda _: (75., 5.7))
    result = await workflow.stage_trigger_wanted(game, from_parking=False)
    assert result["stars"] == 1 and result["jump_attacks"] == 2
    assert bool(result["endpoint_corrections"]) == lose_target
    assert game.browser.input.held_log[-1][0] == "a"
    assert game.browser.input.key_downs == game.browser.input.key_ups
    game.dismiss_reward.assert_awaited_once_with(fresh=True)
    source.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_reward_overlay_is_closed_before_attack_and_refreshed(monkeypatch):
    from cloud_nte.game.combat import basic_attack, combat_capture

    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99))
    monkeypatch.setattr(workflow, "melee_flag_offset", lambda *args, **kwargs: (0., 0.))
    monkeypatch.setattr(workflow, "_read_wanted_frame",
                        AsyncMock(return_value=(False, 0, _blank_frame())))
    monkeypatch.setattr(workflow, "road_geometry", lambda _: (75., 5.7))
    events = []
    game.dismiss_reward.side_effect = lambda **kwargs: events.append("dismiss_reward") or True
    attack = AsyncMock(side_effect=lambda *args, **kwargs: events.append("attack"))
    monkeypatch.setattr(basic_attack, "basic_attack", attack)
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=lambda _: _blank_frame(300, 330))),
                             close=AsyncMock(), set_extra_regions=lambda *a, **kw: None)
    monkeypatch.setattr(combat_capture, "VideoTileSource", lambda *a, **kw: source)
    monkeypatch.setattr(workflow, "wanted_from_corner",
                        lambda *args, **kwargs: SimpleNamespace(stars=1, active=attack.await_count >= 1))

    result = await workflow.stage_trigger_wanted(game, from_parking=False)

    assert result["stars"] == 1
    assert events.index("dismiss_reward") < events.index("attack")
    game.dismiss_reward.assert_awaited_once_with(fresh=True)
    source.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_reward_overlay_close_failure_releases_and_returns_structured_failure(monkeypatch):
    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    monkeypatch.setattr(workflow, "_read_wanted_frame",
                        AsyncMock(return_value=(False, 0, _blank_frame())))
    game.dismiss_reward.side_effect = TaskError("reward_popup_not_closed", "奖励弹窗仍未关闭")

    with pytest.raises(TaskError) as error:
        await workflow.stage_trigger_wanted(game, from_parking=False)

    assert error.value.code == "overworld_v2_reward_overlay_unclosed"
    assert error.value.details["state"]["reward_error"] == "reward_popup_not_closed"
    assert game.browser.input.releases
    game.capture_evidence.assert_awaited()


@pytest.mark.asyncio
async def test_reward_overlay_requires_a_fresh_flag_before_any_attack(monkeypatch):
    from cloud_nte.game.combat import basic_attack

    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99))
    monkeypatch.setattr(workflow, "melee_flag_offset", lambda *args, **kwargs: None)
    monkeypatch.setattr(workflow, "_read_wanted_frame",
                        AsyncMock(return_value=(False, 0, _blank_frame())))
    game.dismiss_reward.return_value = True
    attack = AsyncMock()
    monkeypatch.setattr(basic_attack, "basic_attack", attack)

    with pytest.raises(TaskError) as error:
        await workflow.stage_trigger_wanted(game, from_parking=False)

    assert error.value.code == "overworld_v2_reward_overlay_flag_unconfirmed"
    assert error.value.details["state"] == {"reward_closed": True, "active_slot": 1}
    assert attack.await_count == 0
    game.dismiss_reward.assert_awaited_once_with(fresh=True)
    assert game.browser.input.releases
    game.capture_evidence.assert_awaited()


@pytest.mark.asyncio
async def test_jump_attack_safety_limit_releases_without_star(monkeypatch):
    from cloud_nte.game.combat import basic_attack, combat_capture

    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    monkeypatch.setattr(workflow, "JUMP_ATTACK_MAX_COUNT", 2)
    attack = AsyncMock()
    monkeypatch.setattr(basic_attack, "basic_attack", attack)
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=lambda _: _blank_frame(300, 330))),
                             close=AsyncMock(), set_extra_regions=lambda *a, **kw: None)
    monkeypatch.setattr(combat_capture, "VideoTileSource", lambda *a, **kw: source)
    monkeypatch.setattr(workflow, "wanted_from_corner",
                        lambda *args, **kwargs: SimpleNamespace(stars=0, active=False))
    monkeypatch.setattr(workflow, "_read_wanted_frame",
                        AsyncMock(return_value=(False, 0, _blank_frame())))

    with pytest.raises(TaskError) as error:
        await workflow.stage_trigger_wanted(game, from_parking=False)

    assert error.value.code == "overworld_v2_wanted_unconfirmed"
    state = error.value.details["state"]
    assert state["jump_attacks"] == 2
    assert state["attack_limit"] == {"max_count": 2, "max_seconds": 60.0, "reached": True}
    assert game.browser.input.key_downs == game.browser.input.key_ups
    assert game.browser.input.releases
    source.close.assert_awaited_once()


@pytest.mark.parametrize(("offset", "expected"), [(7.1, ["a"]), (7.7, ["a"]), (-1., ["d"]), (3.6, ["d"]), (4.48, ["d"]), (4.89, ["d"]), (5.0, ["d"]), (5.53, []), (6.2, [])])
async def test_return_stops_at_calibrated_offset_on_the_right_of_white_line(monkeypatch, offset, expected):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "road_geometry", Mock(side_effect=[None, (75., offset), (75., 5.7 if expected else offset), (75., 5.7)]))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._return_from_feiniao(game, "offset", "npc_attack", {}, 25, 1)
    assert result["road_corrections"] == len(expected)
    assert result["road_offset"] == (5.7 if expected else offset)
    assert game.browser.input.key_downs == game.browser.input.key_ups == expected
    assert result["road_scene"]


async def test_road_position_waits_for_last_step_to_settle(monkeypatch):
    game = _make_fake_game()
    readings = [(75., x) for x in (5.4, 4.48, 5.8, 5.75)]
    monkeypatch.setattr(workflow, "road_geometry", Mock(side_effect=readings))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._return_from_feiniao(game, "offset", "npc_attack", {}, 25, 1)
    assert result["road_offset"] == 5.75
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["d"]


async def test_return_cannot_claim_position_on_wrong_side_of_white_line(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "road_geometry", lambda _: (75., -3.5))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    clear = AsyncMock(return_value={"wanted_cleared":True})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError) as exc:
        await workflow._return_from_feiniao(game, "offset", "npc_attack", {}, 25, 1)
    assert exc.value.details["scene"] and exc.value.details["recovery"]["wanted_cleared"]
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["d"]*7
    clear.assert_awaited_once()


async def test_slow_road_approach_can_finish_after_four_corrections(monkeypatch):
    game = _make_fake_game()
    offsets = (11.7, 9., 7.3, 6.6, 5.9, 5.8)
    monkeypatch.setattr(workflow, "road_geometry", Mock(side_effect=[(75., x) for x in offsets]))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._return_from_feiniao(game, "offset", "npc_attack", {}, 30, 1)
    assert result["road_offset"] == 5.8
    assert result["road_corrections"] == 4


def test_suspect_car_and_other_selected_actions_block_f():
    def hit(s, y):
        return TextHit(s, .99, .62, y, .04, .03)
    car = SimpleNamespace(area_fraction=.12)
    both = [hit("驾驶", .54), hit("配合调查", .60)]
    def ready(hits, vehicle):
        return workflow._drive_choice_ready(hits, vision.filter_drive_interaction(hits), car=vehicle)
    assert not ready([hit("乘坐", .55)], car)
    assert not ready(both + [hit("F", .60)], car)
    assert ready(both + [hit("F", .54)], car)
    assert not ready([hit("驾驶", .54), hit("乘坐", .61)], None)


@pytest.mark.asyncio
async def test_patrol_triggers_one_g_and_immediate_search_then_confirms_boarding(monkeypatch):
    game = _make_fake_game()
    hp = SimpleNamespace(active_slot=1, hp_fraction=.91, is_wiped=False)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: hp)
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    car = vision.PoliceCarDetection((.49,.55), (.36,.41,.28,.3), 0., .084, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    import time
    game.police_star_at = time.monotonic() - 16.7
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    prompt_states = iter((True,))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: next(prompt_states))
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: -.14)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: True)
    game.texts.side_effect = AssertionError("高亮驾驶和仪表清晰时不应等待 OCR")
    result = await workflow.stealth_and_board(game)
    assert result["pre_g_box"] == car.bbox
    assert result["g_count"] == 1 and result["boarded"] and result["police_lock"]
    assert game.browser.input.held_log == [("g", .08)]
    turn.assert_not_awaited()
    assert result["g_to_driver_seconds"] >= result["g_to_f_seconds"] >= 0
    assert [call.args[0] for call in game.press.await_args_list] == ["f"]


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 3])
async def test_stealth_uses_g_on_the_road_without_crossing_or_turning(monkeypatch, slot):
    game = _make_fake_game()
    game.police_pickup_member = (slot, "残虹")
    import time
    game.police_star_at = time.monotonic() - 16.7
    game.police_road_at = time.monotonic() - 3.
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: None)
    game.texts.side_effect = AssertionError("按 G 前不读取警察交互")
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=slot, hp_fraction=.9, is_wiped=False))
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    result = await workflow.stage_observe_stealth(game)
    assert result["g_count"] == 1 and game.police_g_at > 0
    assert game.police_approach_hp == .9
    assert 17.0 <= result["star_to_g_seconds"] < 17.4
    assert 3.0 <= result["wait_seconds"] < 3.7
    assert result["search_camera"] == "third_person"
    assert [call.args[0] for call in game.press.await_args_list] == []
    assert game.browser.input.held_log == [("g", .08)]
    turn.assert_not_awaited()


async def test_second_member_trial_approaches_seen_vehicle_without_using_g(monkeypatch):
    import time
    game = _make_fake_game()
    game.police_star_at = time.monotonic()-8
    game.police_pickup_member = (2, "安魂曲")
    car = vision.PoliceCarDetection((.75,.62),(.58,.44,.34,.36),15.,.12,.95,0,0,0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=2,hp_fraction=.98,is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True,"f_to_throttle":.1}))
    result = await workflow.stealth_and_board(game)
    assert result["field_member"] == {"slot":2, "name":"安魂曲"} and result["direct_approach_box"] == car.bbox
    assert result["g_count"] == 0 and "g_to_f_seconds" not in result
    assert result["boarded"] and result["boarding_hp"]["slot"] == 2
    assert game.browser.input.held_log == []
    assert [call.args[0] for call in game.press.await_args_list] == ["f"]


@pytest.mark.asyncio
async def test_camera_stall_does_not_keep_turning(monkeypatch):
    game = _make_fake_game()
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    with pytest.raises(TaskError, match="扫视后未确认"):
        await workflow._scan_road_sector(game, _blank_frame(), -1)
    turn.assert_awaited_once_with(game, -45)
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [-.032, .032])
async def test_scan_uses_new_landmarks_after_losing_the_starting_view(monkeypatch, step):
    game = _make_fake_game()
    before = _blank_frame()
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    monkeypatch.setattr(workflow, "scenery_shift", lambda old, new: None if old is before else step)
    if step < 0:
        assert await workflow._scan_road_sector(game, before, 1) is game.frame.return_value
    else:
        with pytest.raises(TaskError, match="扫视后未确认"):
            await workflow._scan_road_sector(game, before, 1)
    turn.assert_awaited_once_with(game, 45)


def test_scenery_shift_distinguishes_yaw_from_a_static_frame():
    pixels = np.random.default_rng(7).integers(0, 256, (432, 768, 3), dtype=np.uint8)
    assert vision.scenery_shift(pixels, pixels) == 0
    assert vision.scenery_shift(pixels, np.roll(pixels, -85, axis=1)) == pytest.approx(-85/768, abs=.01)


@pytest.mark.asyncio
@pytest.mark.parametrize(("changes", "accepted"), [
    ((-59.2, -61.3), True), ((59.2, 61.3), False), ((-60., None), False), ((-58., -19.), False),
])
@pytest.mark.parametrize("stealth", [True, False])
async def test_scan_checks_obscured_turn_against_two_minimap_views(monkeypatch, changes, accepted, stealth):
    from cloud_nte.game.modules.overworld_v2 import motion

    game = _make_fake_game()
    game.police_allow_stealth = stealth
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: None)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "road_cross_section", lambda *_: (75., 1., 10.))
    values = iter(changes * 3)
    monkeypatch.setattr(motion, "cone_change", lambda *_: next(values))
    if accepted:
        assert await workflow._scan_road_sector(game, _blank_frame(), -1) is game.frame.return_value
        assert game.frame.await_count == 2
    else:
        with pytest.raises(TaskError, match="扫视后未确认"):
            await workflow._scan_road_sector(game, _blank_frame(), -1)


async def test_repeated_stream_frame_cannot_confirm_scan(monkeypatch):
    game = _make_fake_game()
    game.frame.return_value.video_frames = 42
    game.current = game.frame.return_value
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: pytest.fail("重复帧不能确认转向"))
    with pytest.raises(TaskError, match="未收到新的视频帧"):
        await workflow._scan_road_sector(game, game.current.pixels, -1)
    turn.assert_awaited_once()
    game.browser.input.release.assert_awaited_once()


@pytest.mark.parametrize("shoulder", [False, True])
async def test_lost_scout_target_searches_both_sides_and_returns_to_front(monkeypatch, shoulder):
    game = _make_fake_game()
    game.police_g_at = workflow.time.monotonic()
    monkeypatch.setattr(workflow, "road_cross_section", lambda _: (75., 5.7, 7.5) if shoulder else None)
    car = vision.PoliceCarDetection((.6,.55), (.46,.4,.28,.3), 7., .084, .95, 0, 0, 0)
    game.police_scout_lock = (car, game.frame.return_value.pixels, workflow.time.monotonic() - 5)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    scan = AsyncMock(return_value=game.frame.return_value)
    monkeypatch.setattr(workflow, "_scan_road_sector", scan)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    with pytest.raises(TaskError, match="已回正并复核前方和两侧"):
        await workflow._approach_police_car(game)
    assert [call.args[2:] for call in scan.await_args_list] == [(1,15), (-1,15), (-1,15), (1,15)]
    assert [call.kwargs["return_view"] is game.frame.return_value.pixels
            for call in scan.await_args_list] == [False, True, False, True]
    assert game.browser.input.held_log == ([("s", .55)] if shoulder else [])


async def test_reverse_camera_input_alone_does_not_confirm_front(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: .10)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    with pytest.raises(TaskError, match="未能与找车前的路景对齐"):
        await workflow._scan_road_sector(game, _blank_frame(), -1, 15, return_view=_blank_frame())
    game.browser.input.release.assert_awaited_once()


def test_scouted_car_body_matches_with_center_occluded_but_rejects_ambiguous_boxes():
    from pathlib import Path

    import cv2
    body = load_template(Path(__file__).parent / "fixtures/overworld_v2/rear_cruiser.jpg")
    p = _blank_frame()
    p[432:756, 576:1344] = cv2.resize(body, (768, 324))
    car = vision.PoliceCarDetection((.5,.55), (.3,.4,.4,.3), 0., .12, .95, 0, 0, 0)
    current = p.copy()
    current[:, 875:1045] = 0
    assert vision.match_scouted_body(p, car, current, [car]) is car
    assert vision.match_scouted_body(p, car, current, [car, car]) is None
    assert vision.match_scouted_body(p, car, _blank_frame(), [car]) is None


def test_new_vehicle_in_front_invalidates_the_fast_tracker():
    before = _blank_frame()
    after = before.copy()
    after[550:665, 890:1020] = (65, 80, 120)
    assert not vision.road_view_changed(before, before)
    assert vision.road_view_changed(before, after)


def test_recover_unboxed_cruiser_after_walking_and_center_occlusion():
    from pathlib import Path

    import cv2
    body = load_template(Path(__file__).parent / "fixtures/overworld_v2/rear_cruiser.jpg")
    old, new = _blank_frame(), _blank_frame()
    old[540:780, 900:1380] = cv2.resize(body, (480, 240))
    car = vision.PoliceCarDetection((1140/1920, 660/1080), (900/1920, .5, .25, 240/1080),
                                    0., .25*240/1080, .9, 0, 0, 0)
    new[524:824, 880:1480] = cv2.resize(body, (600, 300))
    new[:, 1100:1260] = 0
    found = vision.recover_unboxed_body(old, car, new)
    assert found is not None
    assert found.center == pytest.approx((1180/1920, 674/1080), abs=.01)
    assert found.bbox[2] == pytest.approx(600/1920, abs=.01)
    new[:, 1260:] = 0
    assert vision.recover_unboxed_body(old, car, new) is None


@pytest.mark.parametrize("mirror", [False, True])
async def test_rear_wheel_view_walks_forward_even_after_loss_of_vehicle_box(monkeypatch, mirror):
    from pathlib import Path

    import cv2
    fixtures = Path(__file__).parent / "fixtures/overworld_v2"
    wheel = load_template(fixtures / "rear_wheel_approach.png")
    if mirror:
        wheel = cv2.flip(wheel, 1)
    initial = _blank_frame()
    car = vision.PoliceCarDetection((.5, .60), (.36, .45, .28, .30), 0., .084, .93, 0, 0, 0)
    assert vision.beside_rear_wheel(wheel, car)
    assert not vision.beside_rear_wheel(cv2.cvtColor(cv2.cvtColor(wheel, cv2.COLOR_BGR2GRAY),
                                                      cv2.COLOR_GRAY2BGR), car)
    game = _make_fake_game()
    game.ctx.ocr_profile = "low_cpu"
    drive = load_template(fixtures / "drive_off_camera.jpg")
    game.frame.side_effect = [SimpleNamespace(pixels=p) for p in (initial, initial, initial, initial, wheel, drive)]
    monkeypatch.setattr(workflow, "find_cruiser", lambda p, _: car if p is initial and game.frame.await_count == 1 else None)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True, "f_to_throttle":.1}))
    scan = AsyncMock()
    monkeypatch.setattr(workflow, "_scan_road_sector", scan)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._approach_police_car(game, attempts=range(1, 7))
    assert result["decisions"][-2]["moves"] == [("w", .24)]
    assert result["decisions"][-2]["rear_wheel_step"] == 1
    assert result["decisions"][-2]["box"] is None
    game.press.assert_awaited_once_with("f", settle=0)
    scan.assert_not_awaited()


@pytest.mark.parametrize("new_vehicle", [False, True])
async def test_low_cpu_refreshes_detector_on_a_changed_road(monkeypatch, new_vehicle):
    game = _make_fake_game()
    game.ctx.ocr_profile = "low_cpu"
    game.browser.page = SimpleNamespace(evaluate=AsyncMock())
    initial = game.frame.return_value
    second = SimpleNamespace(pixels=initial.pixels.copy())
    if new_vehicle:
        second.pixels[550:665, 890:1020] = (65, 80, 120)
    game.frame.side_effect = [initial, second, initial]
    car = vision.PoliceCarDetection((.5,.55), (.36,.4,.28,.3), 0., .084, .95, 0, 0, 0)
    detector = Mock(return_value=[car])
    monkeypatch.setattr(workflow, "vehicle_candidates", detector)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "track_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", Mock(side_effect=[False, False, True]))
    monkeypatch.setattr(workflow, "_walk_to_locked_door", AsyncMock(return_value=None))
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True, "f_to_throttle":.1}))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    assert (await workflow._approach_police_car(game, attempts=range(1, 4)))["boarded"]
    assert detector.call_count == (2 if new_vehicle else 1)


@pytest.mark.asyncio
async def test_scan_continues_when_the_locked_cruiser_moves_in_the_correct_direction(monkeypatch):
    game = _make_fake_game()
    prior = SimpleNamespace(center=(.072, .61))
    after = SimpleNamespace(center=(.132, .61))
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: -.048)
    monkeypatch.setattr(workflow, "track_cruiser", lambda *args: after)

    frame = await workflow._scan_road_sector(game, _blank_frame(), -1, cruiser=prior)

    assert frame is game.frame.return_value
    game.frame.assert_awaited_once_with(fresh=True)


def test_historic_edge_of_road_and_off_camera_driver_row():
    from pathlib import Path

    import cv2
    fixtures = Path(__file__).parent / "fixtures" / "overworld_v2"
    road = cv2.resize(load_template(fixtures/"patrol_left_edge.jpg"), (1920, 1080))
    door = cv2.resize(load_template(fixtures/"drive_off_camera.jpg"), (1920, 1080))
    assert vision.patrol_indicator_side(road) == -1
    assert not vision.selected_drive_row(road)
    assert vision.selected_drive_row(door)


def test_stationary_road_and_obstacle_do_not_count_as_forward_motion():
    from pathlib import Path

    from cloud_nte.game.modules.overworld_v2.motion import walking_expansion
    frame = load_template(Path(__file__).parent / "fixtures/overworld_v2/patrol_left_edge.jpg")
    after = frame.copy()
    after[260:320, 454:525] = 255
    assert abs(walking_expansion(frame, after)) < .004


@pytest.mark.asyncio
async def test_motion_probe_switches_method_and_requires_two_complete_groups(monkeypatch, tmp_path):
    from cloud_nte.game.modules.overworld_v2 import motion
    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    monkeypatch.setattr(motion, "road_geometry", lambda _: (90, 5))
    monkeypatch.setattr(motion, "detect_wanted_state", lambda _: SimpleNamespace(active=False))
    monkeypatch.setattr(motion, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1))
    monkeypatch.setattr(motion.asyncio, "sleep", AsyncMock())
    shifts = iter((0, .07, -.07, .07, -.07))
    motion_scales = iter((.03, -.03, .03, -.03))
    monkeypatch.setattr(motion, "scenery_shift", lambda *_: next(shifts))
    monkeypatch.setattr(motion, "walking_expansion", lambda *_: next(motion_scales))
    result = await motion.probe(game, AsyncMock(), AsyncMock())
    assert not result["steps"][0]["passed"]
    assert [s["key"] for s in result["steps"] if s["passed"]] == ["left","right","w","s"]*2
    assert game.browser.police_motion_profile == {"view": "third_person", "method": "sweep"}
    game.press.assert_not_awaited()
    assert (tmp_path/result["report"]).is_file()
    game.browser.input.release.assert_awaited_once()


@pytest.mark.asyncio
async def test_motion_probe_leaves_wanted_character_stationary(monkeypatch, tmp_path):
    from cloud_nte.game.modules.overworld_v2 import motion
    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    monkeypatch.setattr(motion, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    with pytest.raises(TaskError, match="零星"):
        await motion.probe(game, AsyncMock(), AsyncMock())
    game.press.assert_not_awaited()
    assert not game.browser.input.held_log
    game.browser.input.release.assert_awaited_once()


def test_flash_must_alternate_on_the_same_vehicle_roof():
    import cv2
    before = np.random.default_rng(9).integers(55, 110, (540, 960, 1), dtype=np.uint8).repeat(3, axis=2)
    after = before.copy()
    left = vision.PoliceCarDetection((.3,.56), (.2,.46,.2,.2), -14., .04, .95, 0, 0, 0)
    right = vision.PoliceCarDetection((.7,.56), (.6,.46,.2,.2), 14., .04, .95, 0, 0, 0)
    cv2.rectangle(before, (280,244), (287,248), (65,30,245), -1)
    cv2.rectangle(after, (666,245), (673,249), (245,70,20), -1)
    assert vision.flashing_roof_vehicle(before, after, [right, left]) is None
    cv2.rectangle(after, (290,245), (297,249), (245,70,20), -1)
    assert vision.flashing_roof_vehicle(before, after, [right, left]) == left
    assert vision.flashing_roof_vehicle(after, after, [left]) is None


@pytest.mark.parametrize("tail_on_left", [True, False])
def test_patrol_star_indicates_which_way_to_look(tail_on_left):
    from pathlib import Path

    import cv2
    frame = _blank_frame()
    marker = load_template(
        Path(vision.__file__).resolve().parents[2] / "assets" / "police_patrol_indicator.png"
    )
    x = 270 if tail_on_left else 1350
    frame[682:720, x:x+38] = marker
    assert vision.patrol_indicator_side(frame) == (-1 if tail_on_left else 1)
    frame[682:720, x:x+38] = cv2.cvtColor(cv2.cvtColor(marker, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    assert vision.patrol_indicator_side(frame) is None


@pytest.mark.parametrize("tail_on_left", [True, False])
def test_front_door_is_towards_opposite_end_from_tail_lamp(tail_on_left):
    body = np.full((160, 400, 3), 55, dtype=np.uint8)
    car = SimpleNamespace(bbox=(0., 0., 1., 1.))
    assert vision.front_door_landmark(body, car) is None
    x = 16 if tail_on_left else 376
    body[70:92, x:x+10] = (0, 0, 225)
    door = vision.front_door_landmark(body, car)
    assert door["nose"] == ("right" if tail_on_left else "left")
    assert door["x"] == pytest.approx(.57 if tail_on_left else .43)
    assert door["feature"] == "rear_lamp_estimate"
    other_end = 376 if tail_on_left else 16
    body[70:92, other_end:other_end+10] = (0, 0, 225)
    assert vision.front_door_landmark(body, car) is None


@pytest.mark.parametrize("nose, start", [("left", 60), ("right", 190)])
def test_front_window_locates_door_in_either_orientation(nose, start):
    import cv2

    body = np.full((140, 320, 3), 55, dtype=np.uint8)
    patch = cv2.resize(vision._scene_template("police_front_door_left.png"), (86, 60), interpolation=cv2.INTER_AREA)
    if nose == "right":
        patch = cv2.flip(patch, 1)
    body[35:95, start:start+86] = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
    door = vision.front_door_landmark(body, SimpleNamespace(bbox=(0., 0., 1., 1.)))
    assert door["feature"] == "front_window_and_door" and door["nose"] == nose
    assert door["x"] == pytest.approx((start+43)/320 + (.06 if nose == "left" else -.06), abs=.01)


@pytest.mark.asyncio
async def test_visible_front_door_takes_priority_over_turning_away(monkeypatch):
    game = _make_fake_game()
    game.police_g_at = 1.
    car = vision.PoliceCarDetection((.48,.55), (.20,.40,.56,.30), 0., .168, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: {"nose":"right","x":.61})
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1, 2))
    assert game.browser.input.held_log == [("w", .55)]
    workflow._turn_camera_deg.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_close_cruiser_at_right_edge_is_approached_without_another_pan(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.802,.633), (.604,.442,.396,.382), 21., .151, .85, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: None)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "_scan_road_sector", AsyncMock())
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1, 2))
    workflow._scan_road_sector.assert_not_awaited()
    assert game.browser.input.held_log == [("d", .24)]
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_scouted_offcenter_cruiser_walks_before_camera_scan(monkeypatch):
    game = _make_fake_game()
    import time
    car = vision.PoliceCarDetection((.192, .600), (.071, .4663, .2415, .2668),
                                    0., .0644, .95, 0, 0, 0)
    now = time.monotonic()
    game.frame.return_value.captured_at = now
    game.police_scout_lock = (car, game.frame.return_value.pixels, now)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "match_scouted_body", lambda *_: car)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: None)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    walk = AsyncMock(return_value=game.frame.return_value)
    monkeypatch.setattr(workflow, "_walk_to_locked_door", walk)
    scan = AsyncMock()
    monkeypatch.setattr(workflow, "_scan_road_sector", scan)
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1, 2))
    scan.assert_not_awaited()
    assert walk.await_args.args[1] == [("a", .24)]


async def test_stalled_camera_keeps_the_locked_car_when_its_roof_flashes(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.802,.633), (.604,.442,.396,.382), 21., .151, .85, 0, 0, 0)
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: 0.)
    monkeypatch.setattr(workflow, "track_cruiser", lambda *_: None)
    monkeypatch.setattr(vision, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(vision, "detect_police_car_yolo", lambda *_, **__: None)
    monkeypatch.setattr(vision, "cruiser_cabin", lambda _: None)
    monkeypatch.setattr(vision, "flashing_roof_vehicle", lambda old,new,candidates: car if candidates == [car] else None)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    assert await workflow._scan_road_sector(game, _blank_frame(), 1, 25, cruiser=car) is game.frame.return_value
    assert game.police_car_after_scan is car


def test_small_light_box_on_officer_prompt_is_not_a_vehicle(monkeypatch):
    frame = _blank_frame()
    lights = vision.PoliceCarDetection((.671,.559), (.6271,.5102,.0885,.0972), 12., .0086, .97, 180, 150, 25)
    monkeypatch.setattr(vision, "detect_police_car_yolo", lambda *_, **__: None)
    monkeypatch.setattr(vision, "cruiser_cabin", lambda _: None)
    monkeypatch.setattr(vision, "detect_police_car", lambda _: lights)
    # A different interaction row below the candidate does not conceal its lights.
    frame[680:700, 1155:1220] = (155, 35, 245)
    assert vision.find_cruiser(frame, []) is lights
    frame[570:594, 1155:1220] = (155, 35, 245)
    assert vision.find_cruiser(frame, []) is None


async def test_scan_confirms_motion_on_the_side_opposite_the_car(monkeypatch):
    game = _make_fake_game()
    cruiser = SimpleNamespace(center=(.83, .65))
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "track_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "scenery_shift", lambda before, after, side=0: -.081 if side == -1 else None)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    assert await workflow._scan_road_sector(game, _blank_frame(), 1, 13, cruiser=cruiser) is game.frame.return_value
    game.browser.input.release.assert_not_awaited()


@pytest.mark.parametrize(("second_frame_at", "message"), [
    (61., "连续 60 秒未确认可接近的警车"),
    (121., "取车用时超过 120 秒，仍未确认驾驶位"),
])
async def test_live_police_search_ends_and_releases_input_when_no_car_appears(
    monkeypatch, second_frame_at, message
):
    game = _make_fake_game()
    frames = iter((0., second_frame_at))
    clock = 0.

    async def frame(**_kwargs):
        nonlocal clock
        clock = next(frames)
        return game.frame.return_value

    game.frame.side_effect = frame
    monkeypatch.setattr(workflow, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=lambda: 1))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: False)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    monkeypatch.setattr(workflow, "stealth_ready", lambda _: False)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    with pytest.raises(TaskError, match=message) as error:
        await workflow._approach_police_car(game)
    assert error.value.code == "overworld_v2_boarding_failed"
    game.browser.input.release.assert_awaited()
    game.press.assert_not_awaited()


async def test_flashing_roof_counts_as_a_sighting_at_the_search_deadline(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.5, .55), (.36, .41, .28, .3), 0., .084, .95, 0, 0, 0)
    times = iter((0., 61., 62.))
    clock = 0.

    async def frame(**_kwargs):
        nonlocal clock
        clock = next(times)
        return game.frame.return_value

    game.frame.side_effect = frame
    monkeypatch.setattr(workflow, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=lambda: 1))
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "flashing_roof_vehicle", lambda *_: car)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, hp_fraction=1., is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: clock == 62.)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded": True, "f_to_throttle": .1}))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._approach_police_car(game, attempts=range(1, 4))
    assert result["boarded"] and result["decisions"][1]["box"] == car.bbox


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["none", "own", "second_car"])
async def test_clipped_driver_row_after_close_approach(monkeypatch, conflict):
    from pathlib import Path

    import cv2
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.51,.59), (.31,.43,.40,.32), 0., .128, .95, 0, 0, 0)
    other = vision.PoliceCarDetection((.15,.59), (.05,.43,.20,.32), 0., .064, .90, 0, 0, 0)
    fixture = Path(__file__).parent/"fixtures/overworld_v2/drive_off_camera.jpg"
    last = SimpleNamespace(pixels=cv2.resize(load_template(fixture), (1920, 1080)))
    game.frame.side_effect = [game.frame.return_value, last]
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda p: [other] if p is last.pixels and conflict == "second_car" else [])
    monkeypatch.setattr(workflow, "bike_offset", lambda p: (1.,0.) if p is last.pixels and conflict == "own" else None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    monkeypatch.setattr(workflow, "_scan_road_sector", AsyncMock())
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={
        "boarded":True, "evidence":"seat.png", "f_to_throttle":.01
    }))
    result = await workflow._approach_police_car(game, attempts=range(1, 3))
    assert result["boarded"]
    game.press.assert_awaited_once_with("f", settle=0)
    workflow._scan_road_sector.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("nose, target, direction", [("right", .40, "a"), ("left", .60, "d")])
async def test_beside_hood_slides_back_along_door(monkeypatch, nose, target, direction):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.5,.62), (.2,.45,.6,.34), 0., .204, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: {"nose":nose, "x":target})
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=[1])
    assert game.browser.input.held_log == [(direction, .20)]


@pytest.mark.asyncio
async def test_align_before_w_and_continue_tracking_without_turning_away(monkeypatch):
    game = _make_fake_game()
    from time import monotonic
    game.police_g_at = monotonic()
    car = vision.PoliceCarDetection((.31, .56), (.243, .50, .133, .119), -13., .016, .95, 0, 0, 0)
    events = []
    def locate(*args):
        events.append("scan")
        if events.count("scan") == 2:
            return vision.PoliceCarDetection((.49,.56),(.405,.50,.17,.119),-1.,.020,.95,0,0,0)
        return car
    async def hold(key, duration):
        events.append((key, duration))
    monkeypatch.setattr(workflow, "find_cruiser", locate)
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: False)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    game.browser.input.hold.side_effect = hold
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: .08)
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock(side_effect=lambda game, angle: events.append(abs(angle))))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1, 3))
    assert events[:4] == ["scan", pytest.approx(14.44), "scan", ("w", .55)]
    assert 180 not in events
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_bumper_corner_walks_along_flank_then_backs_out_when_blocked(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.64, .59), (.507, .41, .265, .36), 10., .095, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.7,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1,4))
    assert game.browser.input.held_log == [("w", .45), ("w", .45), ("s", .32), ("d", .20), ("w", .24)]
    game.press.assert_not_awaited()
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
async def test_eastbound_pickup_never_replays_a_westbound_demonstration():
    game = _make_fake_game()
    with pytest.raises(TaskError) as error:
        await departure.start_toward_camp(game, _blank_frame(), initial_pose=((.267, 1.587), 90.))
    assert error.value.code == "overworld_v2_reference_spawn"
    game.browser.input.key_down.assert_not_awaited()


@pytest.mark.asyncio
async def test_camp_launch_waits_for_position_if_minimap_fix_missing(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(departure, "_roadside_pose", lambda pixels: None)
    assert await departure.start_toward_camp(game, _blank_frame()) is None
    game.browser.input.key_down.assert_not_awaited()


def _tutorial_game(*scenes, pixels=None):
    game = _make_fake_game(pixels)
    game.texts.side_effect = [
        [TextHit("角色教学", .96, .50, .18, .10, .03)],
        [TextHit("前往", .96, .68, .28, .06, .03)],
        *scenes,
    ]
    game.wait_map = VisualGame.wait_map.__get__(game)
    game.map_ready = AsyncMock(return_value=True)
    return game


_TUTORIAL_CONFIRM = [
    TextHit("是否退出异象空间？", .92, .5, .4, .2, .03),
    TextHit("确定", .96, .58, .62, .06, .03),
]
_TUTORIAL_INTRO = TextHit("角色教学·", .95, .346, .650, .1, .03)
_INTRO_OK = TextHit("确定", .99, .833, .738, .04, .03)


async def test_tutorial_retries_go_once_on_same_live_row_and_confirmed_tabs(monkeypatch):
    rows = [TextHit("前往", .99, .837, y, .05, .03) for y in (.274, .395, .517, .640, .763)]
    tabs = [TextHit(label, .99, x, .17, .08, .03) for label, x in (("角色教学", .52), ("基础教学", .8))]
    game = _make_fake_game()
    dialog = workflow._TutorialExit(go_position=(.838, .274))
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=None, hp_fraction=None))
    for captured, seq, stale, scene, header, taps in [
        (1., 10, False, rows, tabs, 0),
        (3., 22, False, rows, tabs, 0),
        (6., 10, False, rows, tabs, 0),
        (7., 33, True, rows, tabs, 0),
        (8., 42, False, rows, tabs[:1], 0),
        (9., 53, False, rows[1:], tabs, 0),
        (10., 64, False, rows, tabs, 0),
        (15., 75, False, rows, tabs, 1),
        (24., 86, False, rows, tabs, 1),
    ]:
        game.frame.return_value = SimpleNamespace(pixels=None, captured_at=captured, video_frames=seq, stale=stale)
        game.texts.side_effect = [scene, header]
        assert await dialog.observe(game)
        assert game.tap.await_count == taps
    assert game.tap.await_args.args == (.837, .274)
    game.press.assert_not_awaited()


async def test_tutorial_retries_only_a_fresh_matching_intro_once():
    card = [_TUTORIAL_INTRO, _INTRO_OK]
    shifted = [TextHit("角色教学·其他", .98, .346, .65, .1, .03), _INTRO_OK]
    game = _make_fake_game()
    dialog = workflow._TutorialExit()
    for captured, seq, stale, scene, expected in [
        (1., 10, True, card, 0),
        (2., 14, False, card, 1),
        (3., 20, False, card, 1),
        (7., 14, False, card, 1),
        (8., 29, True, card, 1),
        (9., 32, False, card + [_INTRO_OK], 1),
        (10., 36, False, shifted, 1),
        (11., 42, False, card, 2),
        (20., 84, False, card, 2),
    ]:
        game.frame.return_value = SimpleNamespace(pixels=None, captured_at=captured, video_frames=seq, stale=stale)
        game.texts.return_value = scene
        assert await dialog.observe(game)
        assert game.tap.await_count == expected
    assert [c.args for c in game.tap.await_args_list] == [(.833, .738)] * 2
    game.press.assert_not_awaited()


async def test_tutorial_closes_optional_intro_once_before_escape(monkeypatch):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    card = [_TUTORIAL_INTRO, _INTRO_OK]
    game = _tutorial_game([_TUTORIAL_INTRO], card, card, [], [], _TUTORIAL_CONFIRM, [], [])
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99))
    keys = []
    game.press.side_effect = lambda k, **kw: keys.append((k, game.texts.await_count))
    assert (await workflow.stage_clear_wanted_via_tutorial(game))["wanted_cleared"]
    assert keys == [("F1", 0), ("Escape", 7)]
    assert [c.args for c in game.tap.await_args_list[2:]] == [(.833, .738), (.58, .62)]
    x, y, w, h = game.texts.await_args_list[2].args[0]
    assert x < _INTRO_OK.x < x + w and y < _INTRO_OK.y < y + h


async def test_tutorial_waits_for_stable_hud_after_transition_before_escape(monkeypatch):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    card = [_TUTORIAL_INTRO, _INTRO_OK]
    # The first solo-HUD reading is followed by a transition frame. The card,
    # Escape and exit confirmation must each happen once, in that order.
    game = _tutorial_game([_TUTORIAL_INTRO], card, card, [], [], [], [], _TUTORIAL_CONFIRM, [], [])
    base = game.frame.return_value
    game.frame.side_effect = [
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3518, captured_at=1.0),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3519, captured_at=1.1),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3519, captured_at=1.2),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3520, captured_at=1.3),
        # This is the frame3522 white/gray transition from nas4-9f.
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3522, captured_at=1.4),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3524, captured_at=1.5),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3525, captured_at=1.6),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3526, captured_at=1.7),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3527, captured_at=1.8),
        SimpleNamespace(pixels=base.pixels, stale=False, video_frames=3528, captured_at=1.9),
    ]
    readings = iter([
        SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99),
        SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=None),
        SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99),
        SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99),
    ])
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: next(readings, SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=.99)))
    keys = []
    game.press.side_effect = lambda key, **kw: keys.append((key, game.texts.await_count))

    result = await workflow.stage_clear_wanted_via_tutorial(game)

    assert result["wanted_cleared"]
    assert keys == [("F1", 0), ("Escape", 9)]
    assert [c.args for c in game.tap.await_args_list[2:]] == [(.833, .738), (.58, .62)]


@pytest.mark.parametrize(("scene", "taps", "reason"), [
    ([_TUTORIAL_INTRO, _INTRO_OK], 1, "已点击角色教学说明"),
    ([_TUTORIAL_INTRO], 0, "未识别到唯一"),
    ([_TUTORIAL_INTRO, _INTRO_OK, _INTRO_OK], 0, "未识别到唯一"),
    ([_TUTORIAL_INTRO, _TUTORIAL_CONFIRM[1]], 0, "未识别到唯一"),
    ([TextHit("其他说明", .98, .346, .65, .1, .03), _INTRO_OK], 0, "未确认进入角色教学"),
    ([TextHit("角色教学", .96, .5, .18, .1, .03), _INTRO_OK], 0, "未确认进入角色教学"),
])
async def test_tutorial_intro_timeout_reports_actual_step_without_blind_clicks(monkeypatch, scene, taps, reason):
    game = _tutorial_game(scene, scene)
    async def timeout(*, timeout, exit_dialog):
        for _ in range(2):
            assert await exit_dialog.observe(game)
        raise TaskError("map_not_ready", "等待地图超时")
    game.wait_map = timeout
    with pytest.raises(TaskError, match=reason):
        await workflow.stage_clear_wanted_via_tutorial(game)
    assert game.tap.await_count == 2 + taps
    assert [c.args[0] for c in game.press.await_args_list] == ["F1"]


@pytest.mark.parametrize("loading_frames", [0, 14])
async def test_tutorial_escape_only_after_single_character_hud(monkeypatch, loading_frames):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    loading = [TextHit("100%", .95, .95, .95, .05, .03)]
    game = _tutorial_game(*([loading] * loading_frames), [], [], _TUTORIAL_CONFIRM, [], [])
    observed = []

    def vitality(_pixels):
        count = game.texts.await_count - 2
        # The guide also highlights slot 1, but lacks a live health bar.
        return SimpleNamespace(active_slot=1, alive_count=1, hp_fraction=None if count <= loading_frames else .993)

    monkeypatch.setattr(workflow, "read_party_vitality", vitality)
    game.press.side_effect = lambda key, **kw: observed.append((key, game.texts.await_count))
    result = await workflow.stage_clear_wanted_via_tutorial(game)
    assert observed == [("F1", 0), ("Escape", loading_frames + 4)]
    assert game.tap.await_args_list == [call(.50, .18, settle=.6),
                                       call(.68, .28, hover_settle=.5, press_ms=220, settle=1.5),
                                       call(.58, .62, settle=.6)]
    assert result["wanted_cleared"] and result["hud_restored"]
    game.map_ready.assert_awaited_once()


@pytest.mark.parametrize(("scene", "code"), [
    ([TextHit("进入游戏", .95, .5, .86, .15, .05)], "tutorial_title_screen"),
    ([TextHit("账号已在其他设备登录，此客户端被强制下线", .97, .5, .5, .4, .04)], "account_in_use"),
    (TaskError("no_video", "视频断流"), "no_video"),
])
async def test_tutorial_stops_without_input_on_interruption(monkeypatch, scene, code):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    game = _tutorial_game([], scene, _TUTORIAL_CONFIRM)
    # A normal multi-character HUD must not trigger Escape, even with full HP.
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, alive_count=4, hp_fraction=1.))
    with pytest.raises(TaskError) as problem:
        await workflow.stage_clear_wanted_via_tutorial(game)
    assert problem.value.code == code
    assert [c.args[0] for c in game.press.await_args_list] == ["F1"]
    assert game.tap.await_count == 2 and game.texts.await_count == 4
    game.map_ready.assert_not_awaited()
    if code != "no_video":
        assert game.capture_evidence.await_args.kwargs["frame"] is game.frame.return_value


@pytest.mark.asyncio
async def test_f1_tutorial_star_clear_and_failure_check(monkeypatch):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    clear_frame = _blank_frame()
    game = _tutorial_game(_TUTORIAL_CONFIRM, [], [], pixels=clear_frame)
    res = await workflow.stage_clear_wanted_via_tutorial(game)
    assert res["wanted_cleared"] is True
    assert res["stars"] == 0
    assert res["zero_star_evidence"] == game.capture_evidence.return_value
    assert game.capture_evidence.await_args.kwargs["frame"].pixels is clear_frame
    assert [c.args[0] for c in game.press.await_args_list] == ["F1"]

    # Still 1 star after exiting -> must raise TaskError.
    dirty_frame = _blank_frame()
    dirty_frame[285:314, 161:191] = (225, 190, 25)
    dirty_frame[284:305, 219:248] = (225, 190, 25)
    game_dirty = _tutorial_game(_TUTORIAL_CONFIRM, [], [], pixels=dirty_frame)
    with pytest.raises(TaskError) as exc_info:
        await workflow.stage_clear_wanted_via_tutorial(game_dirty)
    assert exc_info.value.code == "overworld_v2_wanted_not_cleared"


@pytest.mark.parametrize(("limit", "fail_count", "completed", "calls"), [(2,2,True,3), (2,3,False,3), (0,1,False,1)])
async def test_routine_restarts_pickup_at_phone_and_only_patrols_after_seating(monkeypatch, limit, fail_count, completed, calls):
    game = _make_fake_game()
    stages = []
    for name, value in (("stage_prepare", {"phone":"active"}), ("stage_flag_and_camp", {}),
                        ("stage_set_camp_time", {}), ("stage_trigger_wanted", {})):
        async def stage(*args, key=name, result=value, **kwargs):
            stages.append(key)
            return result
        monkeypatch.setattr(workflow, name, stage)
    problem = TaskError("overworld_v2_camera_stalled", "扫视未确认", details={
        "recovery": {"wanted_cleared": True, "zero_star_evidence": "zero.png"}, "scene": "failed.png"})
    boarding = AsyncMock(side_effect=[problem]*fail_count + [{"boarded":True}])
    patrol = AsyncMock(return_value={})
    monkeypatch.setattr(workflow, "stealth_and_board", boarding)
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", patrol)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", AsyncMock(return_value={"wanted_cleared":True}))
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5, overworld_v2=SimpleNamespace(max_pickup_retries=limit))
    if completed:
        assert (await workflow.run(game, config)).status == "succeeded"
    else:
        with pytest.raises(TaskError, match="扫视未确认"):
            await workflow.run(game, config)
    assert stages == ["stage_prepare","stage_flag_and_camp","stage_set_camp_time","stage_trigger_wanted"] * calls
    assert boarding.await_count == calls and patrol.await_count == int(completed)
    failures = game.ctx.persisted[-1][2]["rounds"][0]["pickup_failures"]
    assert [f["attempt"] for f in failures] == list(range(1,fail_count+1))


@pytest.mark.parametrize(("code", "details"), [("account_in_use", {}), ("no_video", {}),
    ("overworld_v2_boarding_failed", {"recovery": {"wanted_cleared": False}}),
    ("overworld_v2_camera_stalled", {"recovery": {"wanted_cleared": True}, "driver_evidence":"seat.png"})])
async def test_pickup_retry_requires_recovered_unseated_character(code, details):
    attempt = AsyncMock(side_effect=TaskError(code, code, details=details))
    with pytest.raises(TaskError):
        await workflow.pickup_with_retries(_make_fake_game(), attempt, 2, AsyncMock())
    assert attempt.await_count == 1


async def test_tutorial_recognizes_stopped_driver_when_controls_are_unreadable(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: False)
    clear = AsyncMock(return_value={"stars": 0, "wanted_cleared": True})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    await workflow.survey(game, {"stage": "tutorial", "execute": True})
    clear.assert_awaited_once_with(game, from_driver=True)
    game.texts.assert_not_awaited()


async def test_stale_driver_frame_cannot_authorize_tutorial(monkeypatch):
    game = _make_fake_game()
    game.frame.return_value.stale = True
    monkeypatch.setattr(workflow, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    assert not await workflow._wanted_driver(game)


@pytest.mark.parametrize("wanted", [True, False])
@pytest.mark.parametrize("unknown", [True, False])
async def test_patrol_cleanup_rechecks_the_driver_after_closing_a_failed_stop_map(monkeypatch, wanted, unknown):
    game = _make_fake_game()
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5, overworld_v2=SimpleNamespace())
    failure = TaskError("overworld_v2_reverse_off_lane", "西北倒车未到示范的支路停点", details={
        "map_pose": {"position": (.43953, .35356)}, "map_evidence": "parked.png"})
    if unknown:
        failure = TaskError("overworld_v2_vehicle_map_unknown", "未确认车位", details={"evidence": "unknown.png"})
    monkeypatch.setattr(workflow, "pickup_with_retries", AsyncMock(return_value={"boarding": {"boarded": True}}))
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", AsyncMock(side_effect=failure))
    driver = AsyncMock(side_effect=[False, wanted])
    clear = AsyncMock(return_value={"wanted_cleared": True})
    monkeypatch.setattr(workflow, "_wanted_driver", driver)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError) as caught:
        await workflow.run(game, config)
    assert caught.value is failure and driver.await_count == 2
    assert clear.await_count == int(wanted)
    assert bool(failure.details.get("recovery", {}).get("wanted_cleared")) == wanted


@pytest.mark.parametrize(("completed", "zero", "expect_partial"), [(14, True, True), (0, True, False), (14, False, False)])
async def test_route_interruption_keeps_only_this_runs_confirmed_patrol_as_partial(monkeypatch, completed, zero, expect_partial):
    game = _make_fake_game()
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5, overworld_v2=SimpleNamespace())
    error = TaskError("overworld_v2_reverse_off_lane", "西北支路受阻", details={"map_evidence": "parked.png"})
    async def stop_at_branch(_, settings, *, on_checkpoint, current_round, **kwargs):
        legs = routes.build_demo_route()
        current_round["visited_legs"] = []
        for leg in legs[:completed]:
            label = f"{leg.from_name}->{leg.to_name}"
            current_round["visited_legs"].append(label)
            on_checkpoint(label)
        current_round["materials"] = {"甲硬币": 48}
        raise error
    monkeypatch.setattr(workflow, "pickup_with_retries", AsyncMock(return_value={"boarding": {"boarded": True}}))
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", stop_at_branch)
    monkeypatch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", AsyncMock(return_value={"wanted_cleared": zero}))
    if expect_partial:
        result = await workflow.run(game, config)
        assert result.status == "partial" and not result.verified and "14/17" in result.message
        assert len(result.details["run_visited_legs"]) == 14 and result.details["run_materials"] == {"甲硬币": 48}
        assert not result.details["rounds"][-1]["finished"] and result.details["map_evidence"] == "parked.png"
    else:
        with pytest.raises(TaskError) as failed:
            await workflow.run(game, config)
        assert failed.value is error


async def test_soft_patrol_timeout_preserves_progress_and_clears_once_before_hard_limit(monkeypatch):
    game = _make_fake_game()
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5,
                             overworld_v2=SimpleNamespace(max_minutes=.006))
    monkeypatch.setattr(workflow, "pickup_with_retries", AsyncMock(return_value={"boarding": {}}))

    async def patrol(*_, on_checkpoint, **kwargs):
        on_checkpoint("南门->西门")
        await asyncio.sleep(5)

    async def clear(*_, **kwargs):
        assert game.browser.input.release.await_count
        assert game.capture_evidence.await_count
        return {"wanted_cleared": True, "hud_restored": True, "stars": 0}

    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", patrol)
    monkeypatch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
    tutorial = AsyncMock(side_effect=clear)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", tutorial)
    result = await workflow.run(game, config)
    assert result.status == "partial" and not result.verified
    assert result.details["world_verified"] and result.details["stop_reason"] == "time_limit"
    assert result.details["run_visited_legs"] == ["南门->西门"]
    assert not result.details["rounds"][-1]["finished"]
    tutorial.assert_awaited_once_with(game, from_driver=True)


@pytest.mark.parametrize("reason", ["stale", "tutorial_failed", "cancelled", "occupied", "disconnected"])
async def test_timed_patrol_never_blindly_resumes_or_replays(monkeypatch, reason):
    from cloud_nte.game.runner import execute_steps
    from cloud_nte.planning.routine import RoutineConfig

    game = _make_fake_game()
    game.ctx.emit = Mock()
    game.ctx.cancel_requested = lambda: reason == "cancelled"
    game.frame.return_value.stale = reason == "stale"
    if reason == "disconnected":
        game.browser.input.disconnected = True
    if reason == "occupied":
        game.texts.return_value = [TextHit("账号已在其他设备登录，此客户端被强制下线", .99, .5, .5, .2, .03)]
    monkeypatch.setattr(workflow, "pickup_with_retries", AsyncMock(return_value={"boarding": {}}))
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(workflow, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    tutorial = AsyncMock(side_effect=TaskError("tutorial_exit_missing", "未确认返场"))
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", tutorial)
    mail = AsyncMock()
    monkeypatch.setattr("cloud_nte.game.modules.daily.daily.mail", mail)
    config = RoutineConfig(continue_on_step_failure=True)
    if reason == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await workflow.run(game, config)
    elif reason in ("disconnected", "occupied"):
        with pytest.raises(TaskError) as caught:
            await workflow.run(game, config)
        assert caught.value.code == ("browser_disconnected" if reason == "disconnected" else "account_in_use")
    else:
        result = await execute_steps(game, config, ["overworld_v2", "mail"])
        assert result["status"] == "partial"
        assert result["steps"][1]["code"] == "overworld_drive_unconfirmed"
    assert tutorial.await_count == int(reason == "tutorial_failed")
    assert game.browser.input.release.await_count
    game.ensure_map.assert_not_awaited()
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()
    mail.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_run_and_survey_entrypoints(monkeypatch):
    legs = [f"{leg.from_name}->{leg.to_name}" for leg in routes.build_demo_route()]

    async def patrol(_game, _settings, *, current_round, on_checkpoint, **kwargs):
        current_round["visited_legs"] = []
        for label in legs:
            current_round["visited_legs"].append(label)
            on_checkpoint(label)
        return {"legs_completed": len(legs), "total_pulses": 120, "stuck_recoveries": 0}

    monkeypatch.setattr(workflow, "stage_prepare", AsyncMock(return_value={"party": {"slot": 1}, "phone": "active"}))
    monkeypatch.setattr(workflow, "stage_flag_and_camp", AsyncMock(return_value={"flag_tracked": True, "popup_handled": True}))
    monkeypatch.setattr(workflow, "stage_set_camp_time", AsyncMock(return_value={"target_hour": 10, "confirmed": True}))
    monkeypatch.setattr(workflow, "stage_trigger_wanted", AsyncMock(return_value={"method": "npc_attack", "stars": 1}))
    monkeypatch.setattr(workflow, "stage_observe_stealth", AsyncMock(return_value={"g_count": 1}))
    monkeypatch.setattr(workflow, "stage_board_police_car", AsyncMock(return_value={"boarded": True}))
    monkeypatch.setattr(
        workflow,
        "stage_drive_to_gate_and_patrol",
        AsyncMock(side_effect=patrol),
    )
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", AsyncMock(return_value={"stars": 0, "wanted_cleared": True}))

    game = _make_fake_game()
    config = SimpleNamespace(
        timezone="Asia/Shanghai",
        refresh_hour=5,
        overworld=SimpleNamespace(max_rounds=1, max_minutes=60),
        overworld_v2=SimpleNamespace(
            wanted_method="npc_attack",
            include_northwest=False,
            cruise_throttle_sec=0.28,
            cruise_coast_sec=0.22,
            max_stuck_retries=3,
            target_camp_hour=10,
        ),
    )

    period = workflow.OverworldV2Journal(game, config).day
    game.ctx.account_state["overworld_v2"] = {period: {"rounds": [
        {"finished": False, "route_revision": routes.DEMO_CIRCUIT_REVISION, "visited_legs": legs[:5]},
    ]}}
    result = await overworld_v2.run(game, config)
    assert isinstance(result, StepResult)
    assert result.status == "succeeded"
    assert result.verified is True
    assert result.details["wanted_method"] == "npc_attack"
    assert result.details["total_legs"] == len(routes.build_demo_route())
    assert result.details["run_visited_legs"] == legs
    assert workflow.stage_drive_to_gate_and_patrol.await_args.kwargs["demonstrated"]
    assert game.ctx.persisted  # persisted to overworld_v2 period
    kind, key, _ = game.ctx.persisted[-1]
    assert kind == "overworld_v2"
    assert key.startswith("v2:")

    # Survey plan & sample stage
    plan = await overworld_v2.survey(None, {"stage": "plan", "include_northwest": True})
    assert plan["total_legs"] == len(routes.build_demo_route())
    assert plan["route_revision"] == routes.DEMO_CIRCUIT_REVISION
    assert plan["include_northwest"]
    sample = await overworld_v2.survey(game, {"stage": "boarding"})
    assert sample["stage"] == "boarding"
    assert sample["evidence"] == "evidence.png"
    assert "wanted" in sample and "interaction_status" in sample

    # Config without `overworld` section still resolves defaults & runs cleanly.
    minimal_cfg = SimpleNamespace(
        timezone="Asia/Shanghai",
        refresh_hour=5,
        overworld_v2=SimpleNamespace(max_rounds=1, max_minutes=30),
    )
    game.ctx.account_state = {}
    res_min = await overworld_v2.run(game, minimal_cfg)
    assert res_min.status == "succeeded"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["残虹", "薄荷"])
async def test_configured_police_party_verifies_only_its_preset_and_member(monkeypatch, name):
    from cloud_nte.game.common.party import PartyPanel

    game = _make_fake_game()
    monkeypatch.setattr(workflow, "open_party", AsyncMock(return_value=PartyPanel(4, True)))
    focus = AsyncMock(return_value=PartyPanel(5, False))
    monkeypatch.setattr(workflow, "focus_preset", focus)
    enable = AsyncMock()
    monkeypatch.setattr(workflow, "enable_selected", enable)
    monkeypatch.setattr(workflow, "close_party", AsyncMock())
    monkeypatch.setattr(workflow, "read_party", AsyncMock(return_value={"slot": 5, "members": ["翳", "早雾", name]}))
    settings = workflow.OverworldV2Defaults(team_slot=5, canhong_slot=3)
    if name == "残虹":
        await workflow.verify_canhong_party(game, settings)
        assert workflow.pickup_member(game) == (3, "残虹")
        enable.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="第 5 队未读到 3 号位残虹"):
            await workflow.verify_canhong_party(game, settings)
        enable.assert_not_awaited()
    focus.assert_awaited_once_with(game, 5)


@pytest.mark.parametrize("stage", ["prepare", "boarding", "recovery"])
async def test_police_no_fines_stops_on_confirmed_detention_without_more_input(monkeypatch, stage):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    monkeypatch.setenv("CLOUD_NTE_POLICE_NO_FINES", "1")
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=True))
    monkeypatch.setattr(detention, "pay_fine", AsyncMock(side_effect=AssertionError("no payment")))
    monkeypatch.setattr(detention, "_confirm_fine_modal", AsyncMock(side_effect=AssertionError("no payment")))
    code = "overworld_v2_detention" if stage == "boarding" else "overworld_v2_boarding_failed"
    monkeypatch.setattr(workflow, "_approach_police_car", AsyncMock(side_effect=TaskError(code, "取车失败")))
    tutorial = AsyncMock(side_effect=TaskError("tutorial_exit_missing", "未能消星"))
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", tutorial)
    with pytest.raises(TaskError) as exc:
        if stage == "prepare":
            await workflow.stage_prepare(game)
        else:
            await workflow.stage_board_police_car(game)
    assert exc.value.code == "overworld_v2_detention" and exc.value.details["evidence"] == "evidence.png"
    assert tutorial.await_count == int(stage == "recovery")
    assert game.browser.input.releases
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()
    game.click_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_stage_prepare_recovers_from_detention_and_skips_redundant_teleport(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=True))
    leave_mock = AsyncMock(return_value={"released": True, "fine": 30000, "phone": "active"})
    monkeypatch.setattr(detention, "leave_detention", leave_mock)
    monkeypatch.setattr(workflow, "clear_quest", AsyncMock())
    monkeypatch.setattr(workflow, "verify_canhong_party", AsyncMock(return_value={"slot": 1, "members": ["残虹"]}))
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    phone_mock = AsyncMock(return_value="active")
    monkeypatch.setattr(workflow, "phone_gate", phone_mock)

    game = _make_fake_game()
    res = await workflow.stage_prepare(game)
    assert res["detention"]["fine"] == 30000
    assert res["party"]["slot"] == 1
    assert res["arrival"] == "演训场南侧电话亭"
    leave_mock.assert_awaited_once_with(game, teleport=True)
    phone_mock.assert_not_awaited()
    workflow.clear_quest.assert_awaited_once_with(game)


@pytest.mark.asyncio
async def test_stage_prepare_teleports_before_clearing_quest_and_switching(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    game.find.side_effect = [TextHit("使用复活道具", .98, .5, .23, .1, .02), None]
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=False))
    sequence = Mock()
    sequence.attach_mock(game.click_text, "cancel")
    sequence.teleport = AsyncMock(return_value="active")
    sequence.clear = AsyncMock()
    monkeypatch.setattr(workflow, "clear_quest", sequence.clear)
    sequence.party = AsyncMock(return_value={"slot": 1, "members": ["残虹"]})
    sequence.switch = AsyncMock()
    monkeypatch.setattr(workflow, "phone_gate", sequence.teleport)
    monkeypatch.setattr(workflow, "verify_canhong_party", sequence.party)
    monkeypatch.setattr(workflow, "select_pickup_member", sequence.switch)

    result = await workflow.stage_prepare(game)

    assert result["arrival"] == "演训场南侧电话亭"
    assert sequence.mock_calls == [call.cancel("取消", (.18, .58, .36, .22), timeout=4),
                                   call.teleport(game, teleport=True), call.clear(game),
                                   call.party(game, ANY), call.switch(game)]
    assert sequence.party.call_args.args[1].canhong_slot == 1


async def test_stage_prepare_leaves_quest_untouched_if_booth_is_locked(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=False))
    monkeypatch.setattr(workflow, "phone_gate", AsyncMock(return_value="locked"))
    monkeypatch.setattr(workflow, "clear_quest", AsyncMock())
    assert (await workflow.stage_prepare(game))["arrival"] is None
    workflow.clear_quest.assert_not_awaited()


@pytest.mark.asyncio
async def test_selected_field_slot_uses_confirmed_member_without_a_canhong_search(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=False))
    monkeypatch.setattr(workflow, "clear_quest", AsyncMock())
    monkeypatch.setattr(workflow, "phone_gate", AsyncMock(return_value="active"))
    party = AsyncMock(return_value={"slot": 4, "members": ["残虹", "安魂曲", "早雾", "黑羽"]})
    monkeypatch.setattr(workflow, "prepare_combat_party", party)
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    result = await workflow.stage_prepare(game, settings=workflow.OverworldV2Defaults(
        team_slot=4, has_canhong=False, field_member_slot=2))
    party.assert_awaited_once_with(game, 4, member_slot=2)
    assert workflow.pickup_member(game) == (2, "安魂曲")
    assert result["field_member"]["name"] == "安魂曲"
    assert result["party_selection"] == {"team_slot":4, "slot":2, "name":"安魂曲", "canhong_slot":1,
                                         "roster_complete":True, "stealth":False}
    party.return_value = {"slot":4, "members":["早雾", "安魂曲", "黑羽", "薄荷"]}
    result = await workflow.stage_prepare(game, settings=workflow.OverworldV2Defaults(team_slot=4, has_canhong=False))
    assert result["party_selection"]["canhong_slot"] is None
    assert workflow.pickup_member(game) == (1, "早雾") and not workflow.uses_pickup_stealth(game)

    # Saved direct-mode settings must not override the slot after enabling Canhong.
    async def verify(game, settings):
        assert settings.canhong_slot == 3
        game.police_pickup_member = (3, "残虹")
        return {"slot": 2, "members": ["翳", "薄荷", "残虹", "早雾"]}

    monkeypatch.setattr(workflow, "verify_canhong_party", verify)
    calls = party.await_count
    result = await workflow.stage_prepare(game, settings=workflow.OverworldV2Defaults(
        has_canhong=True, canhong_slot=3, field_member_slot=2))
    assert party.await_count == calls
    assert result["party_selection"] == {"team_slot": 2, "slot": 3, "name": "残虹", "canhong_slot": 3,
                                         "roster_complete": True, "stealth": True}


@pytest.mark.asyncio
async def test_direct_approach_returns_to_attack_side_even_inside_prompt(monkeypatch):
    game = _make_fake_game()
    game.texts.return_value = [TextHit("飞鸟", .98, .62, .55, .06, .03)]
    offsets = iter([(15.7, 2.2), (1., 1.)])
    monkeypatch.setattr(workflow, "melee_flag_offset", lambda _, *, attack_side: next(offsets))
    _, moves, near = await workflow.close_to_feiniao(game, _blank_frame())
    assert near and moves == [("s", 2.1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("wanted", ["hud", "quest", None])
async def test_prepare_clears_leftover_wanted_only_with_hud_or_quest_evidence(monkeypatch, wanted):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    game.find.side_effect = lambda label, *_args, **_kwargs: wanted == "quest" and label == "通缉状态"
    monkeypatch.setattr(workflow, "_read_wanted_frame", AsyncMock(return_value=(wanted == "hud", int(wanted == "hud"), None)))
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=False))
    tracking = AsyncMock(side_effect=[None] if wanted == "hud" else [TaskError("overworld_quest_unknown", "任务追踪不可用"), None])
    clear = AsyncMock(return_value={"wanted_cleared": True})
    monkeypatch.setattr(workflow, "clear_quest", tracking)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    monkeypatch.setattr(workflow, "phone_gate", AsyncMock(return_value="active"))
    monkeypatch.setattr(workflow, "verify_canhong_party", AsyncMock(return_value={"slot": 1}))
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    if wanted:
        result = await workflow.stage_prepare(game)
        assert result["inherited_wanted"]["wanted_cleared"]
        assert tracking.await_count == (1 if wanted == "hud" else 2)
        clear.assert_awaited_once_with(game, from_wanted_road=True)
    else:
        with pytest.raises(TaskError, match="任务追踪不可用"):
            await workflow.stage_prepare(game)
        clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_time_10am_sync_drags_slider_clockwise_when_current_hour_differs(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    game.wait_text.return_value = TextHit("时间系统", .99, .930, .631, .06, .03)
    game.texts = AsyncMock(
        side_effect=[
            [TextHit("13:00", 0.95, 0.50, 0.44, 0.08, 0.03)],
            [TextHit("13:00 > 18:00", 0.95, 0.50, 0.44, 0.12, 0.03)],
            [TextHit("13:00 > 10:00", 0.95, 0.50, 0.44, 0.12, 0.03)],
        ]
    )

    async def fake_find(label, region=None, **kwargs):
        if label == "确认":
            return TextHit("确认", 0.96, 0.85, 0.90, 0.08, 0.03)
        return None

    game.find = AsyncMock(side_effect=fake_find)
    result = await workflow.stage_set_camp_time(game, target_hour=10)
    assert result["confirmed"] is True
    assert result["observed_time"] == [10, 0]
    assert game.drag.await_count == 2
    # First drag advances clockwise from 13:00 (+15 deg) to 18:00 (+90 deg, rightmost edge).
    start_pt, end_pt = game.drag.await_args_list[0].args[:2]
    assert start_pt[0] > 0.50
    assert end_pt[0] > start_pt[0]


def test_police_car_temporal_rejects_static_background_and_detects_flashing_strobe():
    # Static red maple + blue sky over green grass must never trigger.
    static_bg = _blank_frame()
    static_bg[300:460, 500:700] = (30, 140, 40)  # green foliage
    static_bg[350:390, 540:600] = (20, 20, 240)  # red maple leaves
    static_bg[310:350, 580:650] = (240, 80, 20)  # blue sky patch
    assert vision.detect_police_car_temporal([static_bg, static_bg.copy(), static_bg.copy()]) is None

    # Flashing red/blue strobe above two-tone car on asphalt road must trigger.
    base = np.full((1080, 1920, 3), (95, 95, 98), dtype=np.uint8)  # gray asphalt
    base[440:490, 1180:1360] = (210, 210, 210)  # white upper sedan body
    base[490:545, 1180:1360] = (40, 40, 40)     # dark lower body
    f1 = base.copy()
    f1[422:438, 1230:1260] = (25, 25, 255)      # red strobe ON
    f2 = base.copy()
    f2[422:438, 1265:1295] = (255, 65, 20)      # blue strobe ON
    f3 = base.copy()
    f3[422:438, 1230:1260] = (25, 25, 255)      # red strobe ON again

    det = vision.detect_police_car_temporal([f1, f2, f3])
    assert det is not None
    assert det.bearing_deg > 0.0
    assert det.confidence >= 0.55


@pytest.mark.asyncio
async def test_camp_time_retries_escape_until_the_overworld_is_visible(monkeypatch):
    game = _make_fake_game()
    world = iter((False, True, False, False, False, True, True))
    monkeypatch.setattr(workflow, "field_hud", lambda _: next(world))
    title = TextHit("时间系统", .99, .2, .2, .05, .05)
    confirm = TextHit("确认", .99, .88, .92, .05, .05)
    game.find.side_effect = [title, confirm]
    game.texts.return_value = [TextHit("14:00", .99, .5, .47, .1, .1)]

    result = await workflow.stage_set_camp_time(game, target_hour=14)

    assert result["observed_time"] == [14, 0]
    assert result["confirmed"] is True
    assert game.press.await_count == 3
    assert all(call.args == ("Escape",) and call.kwargs == {"settle": .7} for call in game.press.await_args_list)
    game.tap.assert_awaited_once_with(confirm.x, confirm.y, settle=1.0)
    game.wait_text.assert_not_awaited()
    game.wait_map.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("driver_visible", "wanted"), [(True, True), (True, False), (False, True)])
async def test_acquired_car_losing_pose_clears_wanted_and_keeps_drive_error(monkeypatch, driver_visible, wanted):
    game = _make_fake_game()
    failure = TaskError("overworld_v2_gate_pose_lost", "公路失位")
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(side_effect=failure))
    monkeypatch.setattr(workflow, "police_driver_meter", lambda frame: driver_visible)
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda *args: SimpleNamespace(active=wanted))
    clear = AsyncMock(return_value={"wanted_cleared": True, "stars": 0})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError) as raised:
        await workflow.drive_gate_with_recovery(game, just_boarded=True)
    assert raised.value is failure
    if driver_visible and wanted:
        assert failure.details["recovery"]["wanted_cleared"]
        clear.assert_awaited_once_with(game, from_driver=True)
    else:
        assert "recovery" not in failure.details
        clear.assert_not_awaited()
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("measure_gate", [False, True])
async def test_gate_acceptance_stops_batch_without_recovery_on_forced_logout(monkeypatch, tmp_path, measure_gate):
    import json

    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    for name, result in (
        ("stage_prepare", {"phone": "active"}), ("stage_flag_and_camp", {"parking": "road"}),
        ("stage_set_camp_time", {}), ("stage_trigger_wanted", {"stars": 1}),
        ("stage_observe_stealth", {}), ("stage_board_police_car", {"boarded": True, "evidence": "driver.png"}),
    ):
        monkeypatch.setattr(workflow, name, AsyncMock(return_value=result))
    park = AsyncMock(side_effect=TaskError("account_in_use", "游戏已强制下线", "waiting_login"))
    tutorial = AsyncMock()
    detention_entry = AsyncMock()
    monkeypatch.setattr(workflow, "drive_to_camp_gate", park)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", tutorial)
    monkeypatch.setattr(detention, "detention_entry", detention_entry)

    with pytest.raises(TaskError) as error:
        await workflow.survey(game, {"stage": "accept_boarding", "execute": True, "rounds": 2,
                                     "gate_only": True, "measure_gate": measure_gate, "continue_on_failure": True})

    assert (error.value.code, error.value.status) == ("account_in_use", "waiting_login")
    receipt = json.loads((tmp_path / error.value.details["report"]).read_text(encoding="utf-8"))
    assert receipt["stage"] == "gate_failed" and receipt["boarded"]
    assert receipt["failure"] == {"code": "account_in_use", "status": "waiting_login"}
    if measure_gate:
        batch_path = tmp_path / error.value.details["gate_batch_report"]
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        assert batch["status"] == "failed" and batch["gate_precision"]["passed"] == 0
        assert batch["rounds"][0]["failure_code"] == "account_in_use"
        assert batch["rounds"][0]["report"] == error.value.details["report"]
    park.assert_awaited_once()
    tutorial.assert_not_awaited()
    detention_entry.assert_not_awaited()
    game.capture_evidence.assert_not_awaited()
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("seated", "map_result"), [
    (True, "new"), (False, "new"), (True, "scene"), (False, "unknown"), (True, "stale"), (True, "still_wanted"),
])
async def test_early_failed_round_saves_recovered_map_separately_from_the_failure_scene(
        monkeypatch, tmp_path, seated, map_result):
    import json

    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    game.gate_map_phase = "driving"
    original_reads = {"road": 1}
    game.gate_map_reads = original_reads
    prior = (0., (.22, 1.57), object())
    game.last_parked_world_map = prior
    for name, answer in (("stage_prepare", {"phone": "active"}), ("stage_flag_and_camp", {}),
                         ("stage_set_camp_time", {}), ("stage_trigger_wanted", {}), ("stage_observe_stealth", {})):
        monkeypatch.setattr(workflow, name, AsyncMock(return_value=answer))
    recovery = {"wanted_cleared": True, "stars": 0, "zero_star_evidence": "zero.png"}
    if map_result == "still_wanted":
        recovery = {"wanted_cleared": False, "stars": 1}
    details = {"scene": "failure.png", "recovery": recovery}
    if seated:
        details["driver_evidence"] = "seat.png"
    if map_result == "scene":
        details["state"] = {"map_evidence": "failure-map.png"}
    failure = TaskError("overworld_v2_boarding_failed", "取车流程中断", details=details)
    monkeypatch.setattr(workflow, "stage_board_police_car", AsyncMock(side_effect=failure))
    clear = AsyncMock(side_effect=AssertionError("已确认消星"))
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)

    async def map_fix(game):
        assert game.gate_map_phase == "alignment" and game.gate_map_reads == {}
        if map_result == "unknown":
            raise TaskError("overworld_v2_camp_map_unknown", "未确认车位箭头", details={"evidence": "zoomed-map.png"})
        if map_result == "stale":
            return prior[1], 20.
        game.last_parked_world_map = (2., (.33, 1.56), game.frame.return_value)
        return (.33, 1.56), 24.

    locate = AsyncMock(side_effect=map_fix)
    monkeypatch.setattr(workflow, "vehicle_map_fix", locate)
    with pytest.raises(TaskError) as caught:
        await workflow.acceptance_round(game, {"gate_only": seated})
    assert caught.value is failure
    receipt = json.loads((tmp_path / failure.details["report"]).read_text(encoding="utf-8"))
    assert receipt["boarded"] is seated and receipt["recovery"] == recovery
    assert receipt["failure"]["scene"] == "failure.png"
    assert game.gate_map_reads is original_reads and game.gate_map_phase == "driving"
    clear.assert_not_awaited()
    recorded = receipt["failure"]
    if map_result == "still_wanted":
        locate.assert_not_awaited()
        assert "zero_star_evidence" not in receipt and "post_recovery_map" not in recorded
        return
    assert receipt["zero_star_evidence"] == "zero.png"
    if map_result == "scene":
        locate.assert_not_awaited()
        assert recorded["map_evidence"] == "failure-map.png" and recorded["map_context"] == "failure_scene"
        assert "post_recovery_map" not in recorded
    else:
        locate.assert_awaited_once_with(game)
        assert recorded["map_context"] == "after_wanted_cleared" and "map_evidence" not in recorded
        if map_result == "new":
            assert recorded["post_recovery_pose"] == {"position": [.33, 1.56], "heading": 24.}
            assert recorded["post_recovery_map"] == "evidence.png"
        elif map_result == "unknown":
            assert recorded["post_recovery_map"] == "zoomed-map.png" and "post_recovery_pose" not in recorded
            assert recorded["post_recovery_map_error"]["message"] == "未确认车位箭头"
        else:
            assert "post_recovery_map" not in recorded and "post_recovery_pose" not in recorded
            assert recorded["post_recovery_map_error"]["code"] == "overworld_v2_recovery_map_frame"


@pytest.mark.asyncio
async def test_acceptance_preserves_boarding_proof_and_resets_streak_on_failure(monkeypatch, tmp_path):
    import json
    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    for name, result in (
        ("stage_prepare", {"phone":"active"}), ("stage_flag_and_camp", {"parking":"road"}),
        ("stage_set_camp_time", {"confirmed":True}), ("stage_trigger_wanted", {"stars":1}),
        ("stage_observe_stealth", {"g_count":1}), ("stage_board_police_car", {"boarded":True, "evidence":"driver.png"}),
    ):
        monkeypatch.setattr(workflow, name, AsyncMock(return_value=result))
    trial = AsyncMock(return_value={"wanted_cleared":True,"stars":0,"zero_star_evidence":"zero.png"})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", trial)
    first = await workflow.acceptance_round(game, {"clear_wanted":True})
    trial.assert_awaited_once_with(game, from_driver=True)
    assert first["zero_star_evidence"] and first["tutorial"]["stars"] == 0
    assert "round_within_fifteen_minutes" not in first
    assert "round_within_twenty_minutes" not in first
    assert first["consecutive"] == 1 and first["evidence"] == "driver.png"
    workflow.stage_board_police_car.side_effect = TaskError("door_lost", "没找到车门")
    with pytest.raises(TaskError):
        await workflow.acceptance_round(game, {})
    trial.assert_awaited_once_with(game, from_driver=True)
    receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
    assert receipt["consecutive"] == 0 and not receipt["boarded"] and receipt["failure"]["scene"]
    workflow.stage_board_police_car.side_effect = None
    workflow.stage_board_police_car.return_value = {"boarded": True, "evidence": None}
    with pytest.raises(TaskError, match="确认截图"):
        await workflow.acceptance_round(game, {})
    trial.assert_awaited_once_with(game, from_driver=True)
    workflow.stage_board_police_car.return_value = {"boarded": True, "evidence": "driver.png"}
    workflow.stage_board_police_car.side_effect = None
    assert (await workflow.acceptance_round(game, {}))["consecutive"] == 1
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", AsyncMock(side_effect=TaskError("trial", "试用中断")))
    park = AsyncMock(return_value={"stopped": True, "evidence": "fork.png"})
    monkeypatch.setattr(workflow, "drive_to_camp_gate", park)
    doorstep = AsyncMock(return_value=park.return_value)
    monkeypatch.setattr(workflow, "drive_gate_with_recovery", doorstep)
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", AsyncMock(return_value={"legs_completed":14}))
    with pytest.raises(TaskError):
        await workflow.acceptance_round(game, {"patrol":True})
    receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
    assert receipt["boarded"] and receipt["consecutive"] == 2 and receipt["evidence"] == "driver.png"
    assert doorstep.await_args.kwargs["stop_at_doorstep"] is True
    assert receipt["gate"]["stopped"] and receipt["patrol_route"]["legs_completed"] == 14
    park.reset_mock()
    workflow.stage_clear_wanted_via_tutorial.reset_mock()
    parked = await workflow.acceptance_round(game, {"gate_only": True, "hold_at_gate": True})
    assert park.await_count == 1 and park.await_args.kwargs["just_boarded"] is True
    workflow.stage_clear_wanted_via_tutorial.assert_not_awaited()
    assert parked["stage"] == "gate_stopped" and parked["gate"]["evidence"] == "fork.png"

    from cloud_nte.game.modules.overworld_v2 import recording
    park.return_value.update(gate=(.518, .959), target=(.518, .959), position_error=0., position_tolerance=.010,
                             heading=0., map_evidence="final-stop.png",
                             crossing={"evidence": "gate.png", "whole_car_heading": 359.})
    monkeypatch.setattr(recording, "confirm_zero", AsyncMock())
    monkeypatch.setattr(recording, "parked_pose", AsyncMock())
    workflow.stage_board_police_car.return_value.update(
        knockbacks=1, boarding_hp={"slot": 1, "initial": .26, "last": .26, "samples": 3})
    measured = await workflow.acceptance_round(game, {"gate_only": True, "measure_gate": True, "hold_at_gate": True})
    assert measured["gate_measurement"]["passed"] and measured["gate_measurement"]["boarding_hp_verified"]
    assert measured["gate_measurement"]["crossing_evidence"] == "gate.png"
    assert measured["gate_measurement"]["heading_error"] == 1.
    recording.parked_pose.assert_not_awaited()
    recording.confirm_zero.assert_not_awaited()

    workflow.stage_board_police_car.return_value["boarding_hp"]["samples"] = 1
    async def arrive_with_damage(game, **_):
        await vehicle_control.stop_if_driver_in_danger(game, _round_200_damage_frame("stacked"), (.48, 1.42))
        return park.return_value
    park.side_effect = arrive_with_damage
    parked = await workflow.acceptance_round(game, {"gate_only": True, "measure_gate": True, "hold_at_gate": True})
    assert parked["gate_measurement"]["passed"] and not parked["gate_measurement"]["boarding_hp_verified"]
    assert parked["safety"]["vehicle_damage_observed"] and parked["safety"]["character_damage_confirmed"] is None
    assert not parked["safety"]["detention_confirmed"]
    park.side_effect = None
    workflow.stage_board_police_car.return_value["boarding_hp"]["samples"] = 3

    async def overshoot(game, *, just_boarded, on_crossing, crossing_only):
        on_crossing({"at": workflow.time.monotonic(), "evidence": "crossing.png"})
        raise TaskError("overworld_v2_fork_overshot", "车身已过门，未在岔口停稳")

    park.side_effect = overshoot
    with pytest.raises(TaskError, match="未在岔口停稳"):
        await workflow.acceptance_round(game, {"gate_only": True})
    receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
    assert receipt["stage"] == "gate_failed" and not receipt["gate"]["stopped"]
    assert receipt["gate"]["crossing"]["evidence"] == "crossing.png"
    assert receipt["milestones_utc_epoch"]["gate"] > 0

    # On round 200 damage first appeared in the failure photo, after the clearance error.
    with monkeypatch.context() as patch:
        patch.setattr(game, "frame", AsyncMock(return_value=_round_200_damage_frame("stacked")))
        patch.setattr(workflow, "drive_to_camp_gate", AsyncMock(side_effect=TaskError(
            "overworld_v2_obstacle_clearance", "倒车净空不足", details={"map_evidence": "obstacle.png"})))
        clear = AsyncMock(return_value={"stars": 0, "wanted_cleared": True})
        patch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
        patch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
        with pytest.raises(TaskError, match="倒车净空不足"):
            await workflow.acceptance_round(game, {"gate_only": True})
        receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
        assert receipt["safety"]["vehicle_damage_observed"] and receipt["failure"]["scene"]
        assert receipt["stage"] == "gate_failed" and receipt["recovery"]["wanted_cleared"]
        clear.assert_awaited_once_with(game, from_driver=True)

    # A patrol can be under target while the complete task takes longer.
    now = 10.

    async def prepare(_game):
        nonlocal now
        now += 240.
        return {"phone": "active"}

    async def patrol(*_args, **_kwargs):
        nonlocal now
        now += patrol_time
        return {"legs_completed": 13, "within_twenty_minutes": True, "patrol_seconds": patrol_time}

    park.side_effect = None
    monkeypatch.setattr(workflow, "time", SimpleNamespace(monotonic=lambda: now, time=workflow.time.time,
                                                          time_ns=workflow.time.time_ns))
    monkeypatch.setattr(workflow, "stage_prepare", prepare)
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", patrol)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", trial)
    for patrol_time, within_goal in ((660., True), (660.01, False)):
        full = await workflow.acceptance_round(game, {"patrol": True})
        assert full["round_within_fifteen_minutes"] is within_goal
        assert full["round_within_twenty_minutes"] is True
    patrol_time = 1050.
    full = await workflow.acceptance_round(game, {"patrol": True})
    assert full["round_seconds"] == 1290.
    assert full["round_within_fifteen_minutes"] is False
    assert full["round_within_twenty_minutes"] is False
    assert full["phone_to_zero_star_seconds"] == 1050.
    assert full["phone_to_zero_star_within_thirty_minutes"] is True


@pytest.mark.asyncio
async def test_slow_ocr_runs_only_after_releasing_motion(monkeypatch):
    import asyncio
    game = _make_fake_game()
    moving = False
    async def hold(key, seconds):
        nonlocal moving
        assert not moving and 0 < seconds <= .8
        moving = True
        await asyncio.sleep(.01)
        moving = False
    game.browser.input.hold = hold
    game.frame.side_effect = None
    async def texts(*args, **kwargs):
        assert not moving
        await asyncio.sleep(.03)
        return []
    game.texts = texts
    car = vision.PoliceCarDetection((.49,.55),(.36,.41,.28,.3),0.,.084,.96,0,0,0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.8,is_wiped=False))
    with pytest.raises(TaskError, match="驾驶位"):
        await workflow._approach_police_car(game, attempts=range(1, 3))
    assert not moving
    game.browser.input.release.assert_awaited()

def test_real_two_row_driver_prompt_requires_selected_drive_and_aligned_f():
    from pathlib import Path

    frame = _blank_frame()
    sample = load_template(Path(__file__).parent / "fixtures/overworld_v2/police_driver_prompt.png")
    frame[515:661,1090:1340] = sample
    assert vision.selected_drive_row(frame)
    # Keep both option labels and the highlight, but move the F badge to the passenger row.
    key = frame[535:580,1090:1145].copy()
    frame[535:580,1090:1145] = 0
    assert vision.selected_drive_row(frame)
    frame[598:643,1090:1145] = key
    assert not vision.selected_drive_row(frame)
    assert vision.drive_scroll_direction(frame) == -120

@pytest.mark.asyncio
@pytest.mark.parametrize("second,damage,expected_hp", [
    ((1, .05, False), False, .05),
    ((3, .05, True), False, .26),
    ((1, .10, True), True, .10),
    ((1, None, True), True, None),
])
async def test_boarding_stops_only_for_the_active_roles_red_bar(monkeypatch, second, damage, expected_hp):
    game = _make_fake_game()
    game.police_approach_hp = .26
    monkeypatch.setattr(workflow, "read_party_vitality", Mock(side_effect=[
        SimpleNamespace(active_slot=slot, hp_fraction=value, red_hp=red, is_wiped=False)
        for slot, value, red in [(1, .26, False), second]]))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    launch = AsyncMock(side_effect=[None, {"boarded": True, "f_to_throttle": .12}])
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", launch)
    if damage:
        with pytest.raises(TaskError) as error:
            await workflow._approach_police_car(game, attempts=range(1, 4))
        assert error.value.code == "overworld_v2_boarding_damage" and launch.await_count == 1
        assert error.value.details["state"]["red_hp"]
        game.browser.input.release.assert_awaited()
    else:
        result = await workflow._approach_police_car(game, attempts=range(1, 4))
        assert result["unconfirmed_f_presses"] == result["knockbacks"] == 1 and launch.await_count == 2
        assert result["boarding_hp"]["initial"] == .26 and result["boarding_hp"]["last"] == expected_hp


def test_critical_bar_color_survives_a_short_fill_and_rejects_white_hp_or_damage_flash():
    from pathlib import Path

    import cv2

    from cloud_nte.game.combat.combat_hud import red_health_bar
    bar = load_template(Path(__file__).parent / "fixtures/overworld_v2/critical_hp_bar.png")
    assert red_health_bar(bar)
    bar[:, 18:99] = 0
    assert red_health_bar(bar)
    assert not red_health_bar(cv2.cvtColor(cv2.cvtColor(bar, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR))
    bar[:] = (20, 20, 240)
    assert not red_health_bar(bar)


async def test_repeated_low_hp_after_damage_stops_search_before_red(monkeypatch):
    game = _make_fake_game()
    game.police_approach_hp = .8
    game.frame.side_effect = [SimpleNamespace(pixels=_blank_frame(), video_frames=i) for i in (1, 2)]
    health = [SimpleNamespace(active_slot=1, hp_fraction=hp, red_hp=False, is_wiped=False) for hp in (.29,.26)]
    monkeypatch.setattr(workflow, "read_party_vitality", Mock(side_effect=health))
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: None)
    with pytest.raises(TaskError, match="连续处于低血量") as stopped:
        await workflow._approach_police_car(game)
    assert stopped.value.details["state"]["hp"] == .26
    game.browser.input.release.assert_awaited()
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_fixed_walk_reaches_wanted_check_without_interaction_ocr(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "select_pickup_member", AsyncMock())
    named = TextHit("飞鸟", .98, .62, .55, .06, .03)
    game.texts.side_effect = [[], [named]]
    monkeypatch.setattr(workflow, "_read_wanted_frame", AsyncMock(return_value=(True, 1, _blank_frame())))
    with pytest.raises(TaskError) as exc:
        await workflow.stage_trigger_wanted(game)
    assert exc.value.code == "overworld_v2_already_wanted"
    assert game.browser.input.key_downs == ["w", "d"] and game.browser.input.key_ups == ["d", "w"]
    assert game.browser.input.held_log == [("Shift", .08), ("Space", .08), ("Space", .08)] + list(workflow.CAMP_WALK[1:])
    game.texts.assert_not_awaited()
    game.ensure_map.assert_not_awaited()

@pytest.mark.asyncio
async def test_low_hp_at_door_and_clipped_car_still_presses_f(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.4,.62), (.21,.40,.43,.38), -7, .164, .94, 0,0,0)
    sequence = iter((car, None, car))
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: next(sequence))
    monkeypatch.setattr(workflow, "track_cruiser", lambda *args: None)
    monkeypatch.setattr(workflow, "nearby_vehicle", lambda *args: None)
    selected = iter((False, True, True))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: next(selected))
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, hp_fraction=.26, is_wiped=False))
    driver_hud = [TextHit("下车",.97,.91,.51,.04,.03), TextHit("手刹",.97,.91,.61,.04,.03)]
    game.texts.side_effect = [[], driver_hud, driver_hud]
    result = await workflow._approach_police_car(game, attempts=range(1, 5))
    assert result["boarded"] and result["minimum_hp"] == .26
    assert [c.args[0] for c in game.press.await_args_list] == ["f"]
    assert not game.browser.input.moves

@pytest.mark.asyncio
async def test_gate_uses_boarding_result_even_when_external_view_hides_lights(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "find_cruiser", lambda _: pytest.fail("取车后直达南门已确认车辆身份"))
    minimap = Mock(return_value=None)
    monkeypatch.setattr(south_gate, "_roadside_pose", minimap)
    with pytest.raises(TaskError) as error:
        await south_gate.drive_to_camp_gate(game, just_boarded=True)
    minimap.assert_called_once()
    assert error.value.code == "overworld_v2_gate_start"


@pytest.mark.asyncio
async def test_unconfirmed_gate_never_starts_patrol(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(side_effect=TaskError("gate", "未确认南门")))
    cruise = AsyncMock()
    monkeypatch.setattr(workflow, "cruise_route", cruise)
    with pytest.raises(TaskError, match="南门"):
        await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults())
    cruise.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("pose", "mode"), [
    (((.267, 1.587), 257.), "reverse_to_opening"),
    (((.59358, .98759), 320.), "gate"),
])
async def test_last_door_attempt_uses_minimap_before_forward_launch_or_gate_handoff(monkeypatch, pose, mode):
    game = _make_fake_game()
    game.texts.side_effect = AssertionError("高亮驾驶行和驾驶仪表已经可用")
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: events.append("meter") or True)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(workflow, "read_party_vitality",
                        lambda _: SimpleNamespace(active_slot=1, hp_fraction=.12, is_wiped=False))
    monkeypatch.setattr(workflow, "positive_police_speed", lambda _: True)
    events = []

    def verify_vehicle(*args):
        pytest.fail("选中的红色驾驶行已经确认身份，不应再次找车身")

    async def capture(label, **kwargs):
        assert kwargs["frame"] is game.frame.return_value
        events.append("capture")
        return label

    monkeypatch.setattr(workflow, "find_cruiser", verify_vehicle)
    game.press.side_effect = lambda *args, **kwargs: events.append("F")
    game.browser.input.key_down.side_effect = lambda key: events.append("down_" + key)
    game.browser.input.key_up.side_effect = lambda key: events.append("up_" + key)
    game.browser.input.hold.side_effect = lambda key, _: events.append("hold_" + key)
    game.capture_evidence.side_effect = capture

    monkeypatch.setattr(workflow, "_roadside_pose", lambda _: events.append("minimap") or pose)
    monkeypatch.setattr(workflow, "vehicle_map_fix", AsyncMock(side_effect=AssertionError("上车不可开大地图")))
    async def first_turn(game, pixels, *, initial_pose):
        assert initial_pose == pose
        events.append("first_turn")
        game.police_first_gas_at = workflow.time.monotonic()
        return {"point": pose[0], "reverse_seconds": 2.0265}

    monkeypatch.setattr(workflow, "start_toward_camp", first_turn)
    result = await workflow._approach_police_car(game, attempts=range(1, 2), to_camp=True)
    game.press.assert_awaited_once_with("f", settle=0)
    assert result["departure_mode"] == mode and result["police_lock"]
    assert game.gate_launch_anchor[0] == pose
    game.browser.input.key_down.assert_not_awaited()
    if mode == "reverse_to_opening":
        assert events[:4] == ["F", "meter", "minimap", "first_turn"]
        assert result["reverse_seconds"] == 2.0265
    else:
        assert "first_turn" not in events and result["camp_departure"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("armed", [False, True])
async def test_manual_pickup_opens_phone_before_any_driving_input(monkeypatch, armed):
    import importlib
    from pathlib import Path

    from cloud_nte.game.inspection.pause import InspectionPause

    game = _make_fake_game()
    game.manual_phone_on_seat = True
    game.police_manual_reference = "already-recording" if armed else None
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    recorder = SimpleNamespace(start_manual_reference=AsyncMock(return_value="manual-reference"))
    monkeypatch.setattr(importlib, "reload", lambda module: recorder)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: True)
    phone = AsyncMock(return_value=True)
    monkeypatch.setattr(InspectionPause, "phone_visible", phone)
    result = await workflow._launch_locked_cruiser(game, "probe", workflow.time.monotonic(), to_camp=True)
    game.press.assert_awaited_once_with("Escape", settle=.15)
    assert phone.await_count == 2 and result["paused_in_menu"]
    if armed:
        assert result["manual_reference"] == "already-recording"
        recorder.start_manual_reference.assert_not_awaited()
    else:
        recorder.start_manual_reference.assert_awaited_once_with(game)
    assert not game.browser.input.key_downs and not game.browser.input.held_log


@pytest.mark.asyncio
async def test_failed_entry_never_accelerates_on_foot(monkeypatch):
    from time import monotonic

    game = _make_fake_game()
    frame = game.frame.return_value

    async def snapshot(**kwargs):
        game.browser.input.key_down.assert_not_awaited()
        return frame

    game.frame.side_effect = snapshot
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: False)
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    assert await workflow._launch_locked_cruiser(game, "test", monotonic()) is None
    game.browser.input.key_down.assert_not_awaited()
    game.capture_evidence.assert_not_awaited()
    game.texts.assert_not_awaited()


async def test_unconfirmed_roadside_pose_keeps_original_launch_bounds(monkeypatch):
    from time import monotonic

    game = _make_fake_game()
    game.police_doorstep_run = True
    pose = ((.290, 1.597), 254.)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(workflow, "_roadside_pose", lambda _: ((.328, 1.589), 254.6))
    monkeypatch.setattr(workflow, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(workflow, "vehicle_map_fix", AsyncMock(return_value=pose))
    monkeypatch.setattr(workflow, "launch_toward_west", AsyncMock(return_value={"point": pose[0]}))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    await workflow._launch_locked_cruiser(game, "start", monotonic(), to_camp=True)
    workflow.vehicle_map_fix.assert_awaited_once_with(game)
    workflow.launch_toward_west.assert_awaited_once_with(game, pose)


async def test_confirmed_driver_uses_parked_map_when_initial_minimap_cannot_locate_car(monkeypatch):
    from time import monotonic

    game = _make_fake_game()
    pose = ((.273, 1.59), 258.)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(workflow, "_roadside_pose", lambda _: None)
    monkeypatch.setattr(workflow, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(workflow, "vehicle_map_fix", AsyncMock(return_value=pose))
    monkeypatch.setattr(workflow, "start_toward_camp", AsyncMock(return_value={"point": pose[0]}))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    result = await workflow._launch_locked_cruiser(game, "start", monotonic(), to_camp=True)
    workflow._brake_to_rest.assert_awaited_once_with(game, "Space")
    workflow.vehicle_map_fix.assert_awaited_once_with(game)
    assert workflow.start_toward_camp.await_args.kwargs["initial_pose"] == pose
    assert result["boarded"] and result["camp_departure"]["point"] == pose[0]


@pytest.mark.parametrize(("cx", "side"), [(.46, "d"), (.54, "a")])
async def test_close_car_goes_around_front_then_uses_visible_door(monkeypatch, cx, side):
    from pathlib import Path

    import cv2
    car = vision.PoliceCarDetection((cx, .63), (cx-.20, .42, .40, .42), 0., .168, .94, 0, 0, 0)
    front = _blank_frame()
    x = round(cx*1920)
    cv2.rectangle(front, (x-44,710), (x-18,720), (255,25,5), -1)
    cv2.rectangle(front, (x+18,710), (x+45,720), (5,25,255), -1)
    dark = _blank_frame()
    at_door = load_template(Path(__file__).parent / "fixtures/overworld_v2/drive_off_camera.jpg")
    game = _make_fake_game()
    game.police_pickup_member = (1, "残虹")
    game.frame.side_effect = [SimpleNamespace(pixels=p) for p in (front, dark, dark, at_door)]
    monkeypatch.setattr(workflow, "find_cruiser", Mock(side_effect=[car, None, car]))
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "track_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True, "f_to_throttle":.1}))
    result = await workflow._approach_police_car(game, attempts=range(1,6))
    assert result["boarded"]
    assert game.browser.input.held_log == [(side,.22), (side,.22)]
    game.press.assert_awaited_once_with("f", settle=0)


@pytest.mark.parametrize(("mirror", "key"), [(False, "a"), (True, "d")])
async def test_recorded_front_fender_steps_towards_door(monkeypatch, mirror, key):
    from pathlib import Path

    import cv2
    fixtures = Path(__file__).parent / "fixtures/overworld_v2"
    img = load_template(fixtures / "close_front_fender.png")
    if mirror:
        img = cv2.flip(img, 1)
    game = _make_fake_game(img)
    # The actual detector included the player in this very wide box.
    car = vision.PoliceCarDetection((.48,.71), (.002,.431,.96,.56), 0., .54, .9, 0,0,0)
    assert vision.close_front_fender_side(img, car) == key
    assert vision.close_front_fender_side(load_template(fixtures / "rear_wheel_approach.png"), car) is None
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=[1])
    assert game.browser.input.held_log == [(key, .20)]
    game.press.assert_not_awaited()


async def test_close_end_on_body_with_unlit_lamps_is_skirted(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.53,.58), (.39,.38,.28,.40), 0., .112, .9, 0,0,0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=[1])
    assert game.browser.input.held_log == [("a", .22)]


async def test_blocked_front_bumper_backs_clear_before_sliding_to_door(monkeypatch):
    from pathlib import Path

    img = load_template(Path(__file__).parent / "fixtures/overworld_v2/blocked_front_bumper.png")
    game = _make_fake_game(img)
    car = vision.PoliceCarDetection((.2474,.6997), (.0004,.4253,.4939,.5487), -17.7,.271,.9,0,0,0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=1.,is_wiped=False))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1,4))
    assert game.browser.input.held_log == [("a",.16), ("a",.16), ("s",.40), ("a",.48)]


def test_grille_only_lights_must_belong_to_one_vehicle():
    import cv2
    frame = _blank_frame()
    car = vision.PoliceCarDetection((.50,.55), (.25,.40,.50,.30), 0., .15, .95, 0,0,0)
    # Place both strobes below the roof band, as in the stationary front-quarter shot.
    cv2.rectangle(frame, (720,609), (738,617), (255,25,5), -1)
    cv2.rectangle(frame, (775,610), (794,618), (5,25,255), -1)
    assert vision.detect_police_car_yolo(frame, candidates=[car]) is car
    frame[610:619,775:795] = 0
    cv2.rectangle(frame, (1480,610), (1499,618), (5,25,255), -1)
    assert vision.detect_police_car_yolo(frame, candidates=[car]) is None


@pytest.mark.asyncio
async def test_brakes_on_selected_row_during_approach(monkeypatch):
    import asyncio
    from pathlib import Path

    frame = _blank_frame()
    fragment = load_template(
        Path(__file__).parent / "fixtures/overworld_v2/police_driver_prompt.png"
    )
    frame[515:661,1090:1340] = fragment
    x, y, w, h = vision.DOOR_TILE
    door = frame[y:y+h, x:x+w]
    sample = SimpleNamespace(tile=lambda name: door if name == "door" else np.zeros((174,174,3), np.uint8))
    started, released = asyncio.Event(), asyncio.Event()
    async def down(key):
        assert key == "w"
        started.set()
    async def up(key):
        assert key == "w"
        released.set()
    async def capture():
        await started.wait()
        return sample
    ctl = SimpleNamespace(key_down=down, key_up=up)
    source = SimpleNamespace(capture=capture)
    result = await asyncio.wait_for(workflow._walk_to_locked_door(ctl, [("w", 2), ("a", .5)], source), .5)
    assert result is sample and released.is_set()

def test_stealth_ready_distinguishes_eye_from_cooldown():
    import cv2
    frame = _blank_frame()
    eye = vision._scene_template("canhong_stealth_ready.png")
    frame[978:1005,1547:1590] = cv2.cvtColor(eye, cv2.COLOR_GRAY2BGR)
    assert vision.stealth_ready(frame)
    frame[978:1005,1547:1590] = 0
    cv2.putText(frame, "19.7", (1548,1004), cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),1)
    assert not vision.stealth_ready(frame)


@pytest.mark.asyncio
async def test_recasts_ready_stealth_during_search_once(monkeypatch):
    game = _make_fake_game()
    game.police_g_at = 1.
    monkeypatch.setattr(workflow, "stealth_ready", lambda _: True)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.9,is_wiped=False))
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: None)
    monkeypatch.setattr(workflow, "_scan_road_sector", AsyncMock(return_value=game.frame.return_value))
    with pytest.raises(TaskError):
        await workflow._approach_police_car(game, attempts=range(1, 3))
    assert game.browser.input.held_log == [("g", .08)]

@pytest.mark.parametrize(("heading","reverse","expected"), [(88,False,"w"),(88,True,"s"),(178,False,"a"),(130,False,None)])
def test_road_search_follows_camera_relative_road_axis(monkeypatch, heading, reverse, expected):
    from cloud_nte.game.modules.overworld import overworld_field
    monkeypatch.setattr(overworld_field, "cone_bearing", lambda *args: heading)
    frame = _blank_frame()
    assert workflow._along_road_key(frame, frame, (90,7,10), reverse) == expected

@pytest.mark.parametrize("speed", ["000", "003"])
def test_departure_requires_lit_speed_digits_and_kmh(speed):
    from pathlib import Path

    frame = _blank_frame()
    frame[944:998,900:1040] = load_template(
        Path(__file__).parent / "fixtures/overworld_v2" / f"speed_{speed}.png"
    )
    assert bool(vision.positive_police_speed(frame)) == (speed == "003")
    frame[944:998,997:1040] = 0
    assert not vision.positive_police_speed(frame)

@pytest.mark.asyncio
@pytest.mark.parametrize("show_drive", [False, True])
async def test_locked_rear_corner_walks_forward_or_boards_after_30_seconds(monkeypatch, show_drive):
    import itertools
    from pathlib import Path

    import cv2
    root = Path(__file__).parent / "fixtures/overworld_v2"
    frame = _blank_frame()
    frame[488:968,180:892] = cv2.resize(load_template(root / "rear_cruiser.jpg"), (712,480))
    if show_drive:
        frame[435:750,1095:1310] = load_template(root / "rear_highlight_tile.png")
    car = vision.PoliceCarDetection((.28,.67),(.094,.452,.37,.445),-16,.165,.89,0,0,0)
    assert vision.rear_plate_visible(frame, car)
    assert vision.selected_drive_row(frame) == show_drive
    game = _make_fake_game(frame)
    clock = itertools.chain([0.],itertools.repeat(45.))
    monkeypatch.setattr(workflow, "time", SimpleNamespace(time_ns=lambda: 1, monotonic=lambda: next(clock)))
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.4,is_wiped=False))
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True,"evidence":"seat.png","f_to_throttle":.1}))
    if show_drive:
        assert (await workflow.stage_board_police_car(game))["boarded"]
        game.press.assert_awaited_once_with("f",settle=0)
    else:
        with pytest.raises(TaskError):
            await workflow._approach_police_car(game, attempts=[1])
        assert game.browser.input.held_log == [("w", .24)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("left", "side"), [(.15, "d"), (.45, "a")])
async def test_direct_pickup_steps_past_the_nearest_rear_corner_after_stalling(monkeypatch, left, side):
    game = _make_fake_game()
    game.police_pickup_member = (2, "安魂曲")
    car = vision.PoliceCarDetection((left+.2, .67), (left, .45, .4, .44), 0., .176, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [car])
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: None)
    monkeypatch.setattr(workflow, "rear_plate_visible", lambda *_: True)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(
        active_slot=2, hp_fraction=.9, is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: len(game.browser.input.held_log) >= 5)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={
        "boarded": True, "f_to_throttle": .1}))

    result = await workflow._approach_police_car(game, attempts=range(1, 5))

    assert result["boarded"]
    assert game.browser.input.held_log == [(side,.24), (side,.24), ("s",.25), (side,.40), ("w",.62)]
    game.press.assert_awaited_once_with("f", settle=0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("stealth", "mirror"), [(False, False), (False, True), (True, False)])
async def test_rear_wheel_stays_on_the_walk_to_the_door_only_during_direct_pickup(monkeypatch, stealth, mirror):
    game = _make_fake_game()
    slot = 1 if stealth else 2
    game.police_pickup_member = (slot, "残虹" if stealth else "安魂曲")
    # Consecutive boxes in the recording as the player clears the bumper.
    cars = []
    for x, y, w, h in [(.5459, .4357, .3011, .3278), (.5602, .325, .4393, .6582)]:
        left = 1. - x - w if mirror else x
        cars.append(vision.PoliceCarDetection((left+w/2, y+h/2), (left, y, w, h), 0., w*h, .95, 0, 0, 0))
    monkeypatch.setattr(workflow, "find_cruiser", Mock(side_effect=cars))
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: None)
    monkeypatch.setattr(workflow, "rear_plate_visible", lambda _, car: car is cars[0])
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(
        active_slot=slot, hp_fraction=.90, is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: len(game.browser.input.held_log) == 2)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True, "f_to_throttle":.1}))
    result = await workflow._approach_police_car(game, attempts=range(1,4))
    assert game.browser.input.held_log == [("w",.24), ("d",.16) if stealth else ("w",.44)]
    assert result["boarded"] and bool(result["decisions"][1].get("following_rear_wheel")) is not stealth


@pytest.mark.asyncio
@pytest.mark.parametrize(("x", "key"), [(.518, "d"), (.0715, "a")])
async def test_clipped_front_wheel_keeps_search_at_door(monkeypatch, x, key):
    game = _make_fake_game()
    # Round 58 immediately before the first 20-degree pan, and its mirror image.
    car = vision.PoliceCarDetection((x+.20525, .6085), (x,.3621,.4105,.4928), 0., .2023,.95,0,0,0)
    boxes = iter([car, None, None])
    monkeypatch.setattr(workflow, "find_cruiser", lambda *_: next(boxes))
    monkeypatch.setattr(workflow, "vehicle_candidates", lambda _: [])
    monkeypatch.setattr(workflow, "track_cruiser", lambda *_: None)
    monkeypatch.setattr(workflow, "nearby_vehicle", lambda *_: None)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: None)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=3,hp_fraction=.9,is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: len(game.browser.input.held_log) == 3)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True,"f_to_throttle":.1}))
    result = await workflow._approach_police_car(game, attempts=range(1,5))
    assert result["boarded"]
    assert game.browser.input.held_log == [(key,.16), ("s",.18), (key,.16)]
    game.press.assert_awaited_once_with("f", settle=0)


@pytest.mark.asyncio
async def test_failed_road_approach_opens_trial_and_records_failure(monkeypatch):
    game = _make_fake_game()
    failure = TaskError("overworld_v2_camera_stalled","未检测到镜头位移")
    monkeypatch.setattr(workflow, "_approach_police_car", AsyncMock(side_effect=failure))
    recovery = AsyncMock(return_value={"wanted_cleared":True,"stars":0})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", recovery)
    game.current = game.frame.return_value
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    with pytest.raises(TaskError) as caught:
        await workflow.stage_board_police_car(game)
    recovery.assert_awaited_once_with(game, from_wanted_road=True)
    assert caught.value is failure and failure.details["recovery"]["wanted_cleared"]
    assert failure.details["scene"]

@pytest.mark.asyncio
async def test_sweep_returns_visible_drive_row_before_scenery_verification(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    monkeypatch.setattr(workflow, "scenery_shift", lambda *args: pytest.fail("已出现驾驶，应立即把新帧交给上车逻辑"))
    assert await workflow._scan_road_sector(game, game.frame.return_value.pixels, -1) is game.frame.return_value

@pytest.mark.asyncio
async def test_static_door_approach_repositions_until_drive_appears(monkeypatch):
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.5,.60), (.25,.43,.50,.34), 0., .17, .95, 0, 0, 0)
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: car)
    monkeypatch.setattr(workflow, "front_door_landmark", lambda *_: {"nose":"right", "x":.70})
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.5,is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: len(game.browser.input.held_log) >= 5)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True,"evidence":"seat.png","f_to_throttle":.05}))
    result = await workflow._approach_police_car(game, attempts=range(1,8))
    assert ("s", .32) in game.browser.input.held_log
    assert result["boarded"]
    game.press.assert_awaited_once_with("f", settle=0)

@pytest.mark.parametrize(("error","key","seconds"), [
    (-83, "a", .65), (83, "d", .65), (2, None, 0.), (-9, "a", .10), (9, "d", .10),
])
def test_forward_steering_uses_signed_bearing(error, key, seconds):
    assert departure.forward_steering(error) == (key, seconds)


@pytest.mark.asyncio
async def test_logged_left_car_walks_through_two_missed_boxes_and_boards(monkeypatch):
    game = _make_fake_game()
    game.police_shoulder_offset = 6
    monkeypatch.setattr(workflow, "road_cross_section", lambda _: (90, -5, 8))
    box = (.1487, .4809, .2378, .2601)
    car = vision.PoliceCarDetection((.2676,.6110), box, -18., .0619, .95, 0,0,0)
    vehicles = iter((car, None, None))
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: next(vehicles))
    monkeypatch.setattr(workflow, "track_cruiser", lambda *args: None)
    monkeypatch.setattr(workflow, "nearby_vehicle", lambda *args: None)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1,hp_fraction=.8,is_wiped=False))
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: ("w", .36) in game.browser.input.held_log)
    monkeypatch.setattr(workflow, "_launch_locked_cruiser", AsyncMock(return_value={"boarded":True,"evidence":"seat.png","f_to_throttle":.1}))
    result = await workflow._approach_police_car(game, attempts=range(1,5))
    assert result["boarded"]
    assert game.browser.input.held_log == [("a",.24), ("a",.20), ("w",.36)]
    game.press.assert_awaited_once_with("f",settle=0)

def test_gate_line_crossing_rejects_round_57_east_of_the_pillar():
    assert not south_gate._crossed_south_gate((.531946, .987629), (.463698, .854792))
    assert south_gate._crossed_south_gate((.523, .991), (.518, .962))
    assert not south_gate._crossed_south_gate((.531946, 1.02), (.530685, .994846))
    assert not south_gate._crossed_south_gate((.30, 1.01), (.30, .93))
    x, y = routes.GATE
    assert not south_gate._crossed_south_gate((x, y + .02), (x, y))
    assert south_gate._crossed_south_gate((x, y), (x, y - .01))


def test_round197_last_bend_unwinds_toward_midpoint_before_the_gate():
    # Ordered enlarged-map and minimap poses from the drive that reached the
    # recovery zone still facing 344°. Earlier dirt bends keep their own route.
    assert south_gate._gate_runup_course((.551, 1.1452), 323.2) is None
    for point, yaw, min_right in [
        ((.531, 1.122), 333.5, 20.), ((.5218, 1.0949), 337., 22.),
        ((.5179, 1.0745), 335.7, 30.), ((.5135, 1.0475), 346., 24.),
    ]:
        target, error = south_gate._gate_runup_course(point, yaw)
        assert target[0] == pytest.approx(.5195) and target[1] < point[1]
        assert min_right < error < 42.
    for dx, yaw in [(-.008, 348.), (.008, 12.)]:
        _, error = south_gate._gate_runup_course((.5195 + dx, 1.071), yaw)
        assert error * dx < 0.
    for yaw in (0., 1., 359.):
        _, error = south_gate._gate_runup_course((.5195, 1.071), yaw)
        assert abs(error) <= 1.
        assert south_gate._has_gate_line((.5195, 1.071), yaw)


async def test_round197_relocated_runup_steers_while_moving_without_braking_for_a_trim(monkeypatch):
    game = _make_fake_game()
    pose = ((.5179, 1.0745), 335.7)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: pose)
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=pose))
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=RuntimeError("read next yaw")))
    with pytest.raises(RuntimeError, match="read next yaw"):
        await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert game.gate_drive_stage == "门前行进中对正"
    assert ("d", .72) in game.browser.input.held_log


def test_round66_zoomed_out_map_can_launch_toward_gate():
    import math
    from pathlib import Path

    frame = _blank_frame()
    patch = Path(__file__).parent / "fixtures" / "overworld_v2" / "round66_gate_flag_arrow.png"
    frame[315:595, 835:1100] = load_template(patch)
    point, heading = vision.centered_road_map_fix(frame)
    assert point == pytest.approx((.4025, 1.7442), abs=.01)
    delta = routes.angle_diff_deg(routes.bearing_deg(point, routes.GATE), math.degrees(heading))
    assert 0 < delta < 7.
    shifted = _blank_frame()
    shifted[575:855, 835:1100] = frame[315:595, 835:1100]
    shifted_point, shifted_heading = vision.centered_road_map_fix(shifted)
    shifted[525:805, 835:1100] = frame[315:595, 835:1100]
    shifted[805:855] = 0
    second_point, _ = vision.centered_road_map_fix(shifted)
    assert second_point == pytest.approx(shifted_point, abs=.001)
    assert shifted_heading == pytest.approx(heading)
    frame[365:410,965:1010] = 0  # Hide the purple gate. The flag alone cannot give the scale.
    assert vision._gate_and_flag_fix(frame, heading) is None


@pytest.mark.asyncio
async def test_launch_failure_keeps_the_driver_evidence(monkeypatch):
    game = _make_fake_game()
    seat = _blank_frame()

    async def fail_after_seating(game, **kwargs):
        game.police_seated_frame = seat
        raise TaskError("overworld_v2_vehicle_map_unknown", "定位失败")

    monkeypatch.setattr(workflow, "_approach_police_car", fail_after_seating)
    clear = AsyncMock()
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError) as exc:
        await workflow.stage_board_police_car(game, to_camp=True)
    clear.assert_awaited_once_with(game, from_driver=True)
    assert exc.value.details["driver_evidence"]
    assert game.capture_evidence.await_args_list[0].kwargs["frame"] is seat


def test_fork_accepts_west_branch_without_turning_back_to_pin():
    assert south_gate._at_fork((.4647, .9390))  # Round 57 stayed here seeking the exact pin.
    assert not south_gate._at_fork(routes.GATE)
    assert not south_gate._at_fork((.61, .94))
    assert not south_gate._at_fork((.25, .79))


def test_fork_accepts_the_surveyed_inside_staging_pose_without_stopping_on_the_gate():
    assert south_gate._at_fork((.5139462348, .9607058197))  # Manual checkpoint before the west turn.
    assert south_gate._at_fork((.5231142947, .9613966088))  # First inside fix in round 96.
    assert south_gate._at_fork((.4920542494, .9623114829))  # Parked short-reverse entry in round 124.
    assert not south_gate._at_fork((.5194, .973))
    assert not south_gate._at_fork((.537, .9607))


@pytest.mark.asyncio
async def test_gate_parking_handoff_requires_two_consecutive_zero_speed_frames(monkeypatch):
    game = _make_fake_game()
    speed = Mock(side_effect=[True, False, True, True])
    monkeypatch.setattr(south_gate, "stopped_police_meter", speed)

    await south_gate._stop_for_parking(game, (.521, .960), 0.)

    assert game.browser.input.held_log == [("Space", .38)] * 4
    assert game.frame.await_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(("pos", "heading", "follow_fork_center"), [
    ((.4647, .9390), 302., False),
    ((.501, .963), 333., True),
    ((.4920542494, .9623114829), 323., False),
    ((.4959050417, .9624385238), 324., False),
    ((.5187, .9655), 347.5, False),
])
async def test_fork_handoff_rejoins_the_correct_branch(monkeypatch, pos, heading, follow_fork_center):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(return_value={"gate": pos, "heading": heading}))
    cruise = AsyncMock(return_value=[])
    monkeypatch.setattr(workflow, "cruise_route", cruise)
    monkeypatch.setattr(workflow, "_brake_to_rest", AsyncMock())
    await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults())
    legs = cruise.await_args.args[1]
    assert legs[0].start == pos and cruise.await_args.kwargs["initial_heading"] == heading
    assert routes.GATE not in legs[0].points
    assert (routes.INNER_FORK in legs[0].points) is follow_fork_center
    assert legs[1:] == routes.build_route()[1:]
    assert legs[-1].to_name == "中央内院"


@pytest.mark.asyncio
async def test_courtyard_turn_backs_up_and_stops_to_settle(monkeypatch):
    game = _make_fake_game()
    leg = routes.build_route()[10]
    brake = AsyncMock()
    monkeypatch.setattr(driving, "_brake_to_rest", brake)
    monkeypatch.setattr(driving, "_patrol_speed_wait", AsyncMock(return_value=True))
    poses = AsyncMock(return_value=(leg.end, 276., True))

    await driving.cruise_leg(game, leg, first_waypoint=len(leg.points) - 1, pose_reader=poses,
                             outgoing_point=routes.build_route()[11].points[1])

    assert "s" in game.browser.input.key_downs and "s" in game.browser.input.key_ups
    driving._patrol_speed_wait.assert_awaited_once_with(game, .90, brake_bands=driving.PATROL_BRAKE_BANDS,
                                                     road_speed=False)
    assert "d" in game.browser.input.key_downs and "d" in game.browser.input.key_ups
    assert brake.await_count == 2
    game.browser.input.hold.assert_not_awaited()


def test_courtyard_turn_uses_marked_space_only_when_the_rear_points_that_way():
    turn, onward = routes.build_route()[9:11]
    incoming, corner, outgoing = turn.points[-3], turn.end, onward.points[1]
    assert driving.courtyard_backing_steer(corner, 322., incoming, corner, outgoing) == "d"
    assert driving.courtyard_backing_steer(corner, 279., incoming, corner, outgoing) is None
    assert driving.courtyard_backing_steer(corner, 95., incoming, corner, outgoing) is None


@pytest.mark.asyncio
async def test_diagnostic_stops_at_the_requested_leg_and_keeps_the_next_checkpoint(monkeypatch):
    game = _make_fake_game()
    first, last = routes.build_route()[:2]
    cruise = AsyncMock(return_value=[
        driving.CruiseResult(leg.index, leg.from_name, leg.to_name, leg.terrain, leg.end, 2, 0, True)
        for leg in (first, last)
    ])
    monkeypatch.setattr(workflow, "cruise_route", cruise)
    brake = AsyncMock()
    monkeypatch.setattr(workflow, "_brake_to_rest", brake)
    monkeypatch.setattr(workflow, "vehicle_map_fix", AsyncMock(return_value=(last.end, 0.)))

    result = await workflow.stage_drive_to_gate_and_patrol(
        game, workflow.OverworldV2Defaults(), parked_gate={"gate": routes.INNER_FORK, "heading": 0.}, end_leg_index=2,
    )

    assert [leg.index for leg in cruise.await_args.args[1]] == [1, 2]
    assert result["legs_completed"] == result["last_leg_index"] == 2
    assert result["next_leg_index"] == 3
    assert result["within_twenty_minutes"] is None
    brake.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_diagnostic_rejects_combining_an_intermediate_stop_with_tutorial(monkeypatch):
    game = _make_fake_game()
    locate = AsyncMock()
    monkeypatch.setattr(workflow, "vehicle_map_fix", locate)

    with pytest.raises(ValueError, match="保留分段停车现场"):
        await workflow.survey(game, {"stage": "driving", "execute": True, "start": "fork",
                                     "end_leg_index": 2, "clear_after_patrol": True})

    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("shift", "yaw", "opens_map"), [(0.001, 290., False), (0.011, 290., True), (0.001, 312., True)])
async def test_diagnostic_resumes_a_verified_stop_only_if_car_has_not_moved(monkeypatch, shift, yaw, opens_map):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    position = routes.build_route()[1].end
    headings = iter((np.radians(290.), np.radians(yaw)))
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: next(headings))
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(vehicle_control, "_checkpoint_motion", lambda *_: (shift, 0.))
    await vehicle_control.record_segment_stop(game, 3, position, 292.)
    game.vehicle_map_opens = 7

    async def map_open(game):
        game.vehicle_map_opens += 1
        return position, 296.

    locate = AsyncMock(side_effect=map_open)
    drive = AsyncMock(return_value={})
    monkeypatch.setattr(workflow, "vehicle_map_fix", locate)
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", drive)

    result = await workflow.survey(game, {"stage": "driving", "execute": True, "start": "patrol_checkpoint",
                                          "route_revision": routes.ROUTE_REVISION, "leg_index": 3, "waypoint_index": 1})

    assert locate.await_count == int(opens_map)
    assert result["vehicle_world_map_opens"] == int(opens_map)
    assert drive.await_args.kwargs["parked_gate"] == {"gate": position, "heading": 296. if opens_map else 292.}
    assert game.browser.police_segment_stop is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outside", [True, False])
async def test_patrol_exit_checks_parked_position_on_world_map(monkeypatch, outside):
    game = _make_fake_game()
    patrol = routes.build_route()
    exit_leg = routes.south_exit_leg(patrol)
    predicted = driving.CruiseResult(exit_leg.index, exit_leg.from_name, exit_leg.to_name,
                                    exit_leg.terrain, exit_leg.end, 0, 0, True)
    parked = exit_leg.end if outside else routes.INNER_FORK
    monkeypatch.setattr(workflow, "cruise_route", AsyncMock(return_value=[predicted]))
    monkeypatch.setattr(workflow, "vehicle_map_fix", AsyncMock(return_value=(parked, 180.)))
    monkeypatch.setattr(workflow, "_brake_to_rest", AsyncMock())
    kwargs = {"parked_gate": {"gate": routes.INNER_FORK, "heading": 0.}, "exit_after_patrol": True}

    if outside:
        result = await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults(), **kwargs)
        assert result["exited"] and result["final_position"] == list(parked)
    else:
        with pytest.raises(TaskError) as error:
            await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults(), **kwargs)
        assert error.value.code == "overworld_v2_exit_unconfirmed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("position", "heading"), [((.927, .450), 164.), ((.902821, .426584), 160.41)])
async def test_northeast_bridge_exit_keeps_going_after_leaving_deck(position, heading):
    game = _make_fake_game()
    bridge, road = routes.build_route()[4:6]
    pose = AsyncMock(return_value=(position, heading, True))

    result = await driving.cruise_leg(
        game, bridge, first_waypoint=len(bridge.points)-1, stop_at_end=True,
        outgoing_point=road.points[1], pose_reader=pose,
    )

    assert result.completed and result.pulses == 0
    assert [event["name"] for event in result.bridge_events] == ["东北斜桥驶出"]


@pytest.mark.asyncio
@pytest.mark.parametrize("index,expected", [(5, ["东北斜桥入口", "东北斜桥驶出"]),
                                            (7, ["东南桥东端入口", "东南桥西端驶出"])])
async def test_bridge_coasts_and_logs_travel_direction(monkeypatch, index, expected):
    game = _make_fake_game()
    game.gate_speed_band = "20+"
    leg = routes.build_route()[index-1]
    poses = []
    for a, b in zip(leg.points, leg.points[1:]):
        heading = routes.bearing_deg(a, b)
        if b in routes.BRIDGE_POINTS:
            start, end = ((routes.NORTHEAST_BRIDGE_ENTRY, routes.NORTHEAST_BRIDGE_EXIT) if index == 5 else
                          (routes.SOUTHEAST_BRIDGE_ENTRY, routes.SOUTHEAST_BRIDGE_EXIT))
            heading = routes.bearing_deg(start, end)
            a = routes.segment_progress(a, start, end)["closest"]
            b = routes.segment_progress(b, start, end)["closest"]
        poses.extend([(a, heading, True), (b, heading, True)])
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    result = await driving.cruise_leg(game, leg, pose_reader=AsyncMock(side_effect=poses))
    assert [e["name"] for e in result.bridge_events] == expected
    assert "w" not in game.browser.input.key_downs
    assert ("Space", .22) in game.browser.input.held_log

def test_yellow_sapling_line_and_round59_wall_miss():
    # Registered from the user's successful 00:09 video frame.
    point, heading = (.573, 1.52043), 352.84
    assert abs(departure._gate_intercept(point, heading)) < departure.GATE_HALF_WIDTH
    assert departure._gate_intercept((.59358, .98759), 320) > departure.GATE_HALF_WIDTH
    assert departure.departure_mode(point, heading) == "different_spawn"
    assert departure.departure_mode((routes.GATE[0], routes.GATE[1] + .045), 0.) == "gate"
    assert departure.departure_mode((.59358, .98759), 320) == "gate"
    assert departure.departure_mode((.268, 1.60), 277) == "reverse_to_opening"


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck", [True, False])
async def test_round_200_reverse_continues_through_hits_unless_stuck(monkeypatch, stuck):
    game = _make_fake_game()
    origin = (.26865, 1.60739)
    hit = _round_200_damage_frame("stacked")
    game.frame.return_value = hit
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: stuck)
    position = origin if stuck else (origin[0], origin[1] + .035)
    monkeypatch.setattr(south_gate, "vehicle_landmark_fix", lambda _: position)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(position, 0.)))
    if stuck:
        with pytest.raises(TaskError) as failure:
            await south_gate._back_away(game, origin, 0.)
        assert failure.value.code == "overworld_v2_driver_danger"
        assert game.browser.input.held_log == [("s", .5)] * 3
        game.browser.input.release.assert_awaited_once()
    else:
        assert await south_gate._back_away(game, origin, 0.) == (position, 0.)
        assert game.capture_evidence.await_count == 1
        game.browser.input.release.assert_not_awaited()
    assert game.capture_evidence.await_args.kwargs["frame"] is hit


@pytest.mark.asyncio
@pytest.mark.parametrize(("backward", "expected"), [(True, 3), (False, 6)])
async def test_obstacle_reverse_ends_at_clearance_or_three_seconds(monkeypatch, backward, expected):
    game = _make_fake_game()
    origin = (.580, 1.201)
    sign = 1 if backward else -1
    samples = iter((origin[0], origin[1] + sign * n * .012) for n in range(1, 7))
    monkeypatch.setattr(south_gate, "vehicle_landmark_fix", lambda _: next(samples))
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=lambda game, point, **kw: (point, 0.)))
    if backward:
        await south_gate._back_away(game, origin, 0.)
    else:
        with pytest.raises(TaskError) as error:
            await south_gate._back_away(game, origin, 0.)
        assert error.value.code == "overworld_v2_obstacle_clearance"
    assert game.browser.input.held_log == [("s", .5)] * expected
    brake.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_reverse_rechecks_clearance_after_braking_on_slope(monkeypatch):
    game = _make_fake_game()
    obstacle = (.48, 1.35)
    rolling = iter([(.48, 1.383), (.48, 1.389)])
    parked = AsyncMock(side_effect=[((.48, 1.367), 1.), ((.48, 1.388), 2.)])
    monkeypatch.setattr(south_gate, "vehicle_landmark_fix", lambda _: next(rolling))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", parked)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    assert await south_gate._back_away(game, obstacle, 0.) == ((.48, 1.388), 2.)
    assert parked.await_count == 2
    assert game.browser.input.held_log == [("s", .5), ("s", .5)]


@pytest.mark.asyncio
async def test_road_obstacle_relaunch_keeps_power_until_past_contact_point(monkeypatch):
    game = _make_fake_game()
    obstacle = (.5, 1.3)
    samples = iter([((.49, 1.315), 12., True), ((.485, 1.307), 12., True),
                    ((.48, 1.29), 12., True)])
    ctl = game.browser.input

    async def read(*args, **kwargs):
        assert ctl.key_downs == ["w"] and ctl.key_ups == []
        return next(samples)

    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    assert await south_gate._drive_past_road_obstacle(game, (.5, 1.325), obstacle, 0., "d", .35) == (.48, 1.29)
    assert ctl.held_log == [("d", .35)]
    assert ctl.key_ups == ["w"]


@pytest.mark.asyncio
async def test_gate_hands_off_to_parking_after_passing_old_fork_stop_box(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    position = (.538, .949)
    assert not south_gate._at_fork(position)
    assert workflow.parking.can_align_parking(position)
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (position, 0.))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=(position, 0.)))
    settled = ((.538, .948), 0.)
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=settled))
    stop = AsyncMock()
    align = AsyncMock(return_value=(workflow.parking.TARGET, 0., []))
    monkeypatch.setattr(south_gate, "_stop_for_parking", stop)
    monkeypatch.setattr(south_gate, "align_parking", align)
    steps = Mock()
    steps.attach_mock(stop, "stop")
    steps.attach_mock(align, "align")

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["gate"] == workflow.parking.TARGET
    assert steps.mock_calls == [call.stop(game, position, 0.), call.align(game, tracked_pose=settled)]
    game.browser.input.key_down.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_red_box_handoff_uses_measured_clearance_and_corrects_final_pose(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    x = workflow.parking.TARGET[0]
    approach = (x, routes.GATE[1] + .054)
    cleared = (x, routes.GATE[1] - workflow.parking.GATE_INSIDE_DEPTH - .001)
    crossing = {"to": cleared, "position_source": "minimap", "whole_car_heading": 359.}
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (approach, 359.))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=(approach, 359.)))
    monkeypatch.setattr(south_gate, "_align_and_cross", AsyncMock(return_value=(cleared, 359., crossing, [])))
    park = AsyncMock(return_value=(workflow.parking.TARGET, 0., []))
    monkeypatch.setattr(south_gate, "align_parking", park)

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    park.assert_awaited_once_with(game, tracked_pose=(cleared, 359.))
    assert result["crossing"] == crossing and result["stopped"]
    assert result["gate"] == workflow.parking.TARGET and result["heading"] == 0.


@pytest.mark.asyncio
async def test_gate_map_fix_waits_for_the_driving_arrow_after_closing_the_map(monkeypatch):
    game = _make_fake_game()
    pose = ((.510, 1.030), 8.)
    game.last_parked_world_map = (0., pose[0], game.frame.return_value)
    mini = object()
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=pose))
    arrow = Mock(side_effect=[None, None, .1])
    monkeypatch.setattr(south_gate, "arrow", arrow)
    anchor = Mock(return_value=(pose, mini, 2.))
    monkeypatch.setattr(south_gate, "launch_reference", anchor)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    assert await south_gate._gate_map_fix(game) == pose
    assert arrow.call_count == 3 and anchor.call_count == 1
    assert game.gate_previous_mini is mini and game.gate_heading_bias == 2.
    assert game.gate_entry_fix == {"position": pose[0], "heading": pose[1], "map_evidence": "evidence.png"}
    assert game.capture_evidence.await_args.kwargs["frame"] is game.frame.return_value


def test_gate_projection_uses_the_drivable_opening_beside_the_right_pillar():
    assert not south_gate._has_gate_line((.52951, 1.01152), 355.84)
    assert not south_gate._has_gate_line((.53106, 1.01954), 343.78)
    assert not south_gate._has_gate_line((.5552, .9887), 355.8)
    assert south_gate._has_gate_line((.519, routes.GATE[1] + .05), 0.)


def test_runup_moves_toward_lane_only_with_clearance_to_straighten():
    observed = (.5411, 1.0510)
    assert .025 < south_gate._runup_distance(observed, 325.2) < .045
    assert south_gate._runup_distance(observed, 35.) is None
    assert south_gate._runup_distance((observed[0], routes.GATE[1] + .022), 325.2) is None
    assert south_gate._runup_distance((.519, observed[1]), 0.) is None


@pytest.mark.asyncio
async def test_unwind_before_axle_reaches_centerline(monkeypatch):
    game = _make_fake_game()
    observed = (.5308247, 1.0248837), 332.3
    aligned = (.520, 1.023), 359.
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[observed, aligned]))
    moves = []
    assert await south_gate._adjust_gate_pose(game, *observed, moves) == aligned
    assert [(move["gear"], move["steer"]) for move in moves] == [("w", "d"), ("w", "d")]
    assert game.browser.input.held_log == [("w", .90), ("w", 1.10)]


@pytest.mark.asyncio
async def test_stopped_gate_retries_estimate_until_calibrated_position(monkeypatch):
    game = _make_fake_game()
    previous = (.54652, 1.05624)
    observed = (.545, 1.054)
    game.gate_entry_anchored = True
    game.gate_speed_band = "zero"
    samples = iter([(previous, True), (observed, False)])

    async def sample(game, point, *, check_road, **kwargs):
        assert check_road and point == previous
        fix, game.gate_pose_estimated = next(samples)
        return fix, 319., True

    monkeypatch.setattr(south_gate, "_read_gate_pose", sample)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    assert await south_gate._gate_road_pose(game, previous) == (observed, 319., True)


@pytest.mark.asyncio
async def test_gate_recovers_physical_y_from_the_anchor_calibrated_minimap(monkeypatch):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_road_offset = (0., .04)
    estimated = (.5143, .934)
    relative = AsyncMock(return_value=((.5143, .9987), 3.18, True))
    road = Mock(return_value=(.5143, .894))
    monkeypatch.setattr(south_gate, "read_vehicle_pose", relative)
    monkeypatch.setattr(south_gate, "_gate_landmark", lambda _: None)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", road)

    point, heading, seated = await south_gate._read_gate_pose(
        game, (.5143, .9987), expected=estimated, check_road=True,
    )

    assert point == pytest.approx(estimated) and heading == 3.18 and seated
    assert road.call_args.args[1] == pytest.approx((.5143, .894))
    assert relative.await_args.kwargs["motion_only"]


@pytest.mark.asyncio
async def test_gate_approach_does_not_trust_a_single_false_near_door_match(monkeypatch):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_motion_only = False
    true_position = (.540, 1.358)
    false_gate_fix = (.540, 1.062)
    driving_pose = AsyncMock(return_value=(false_gate_fix, 331.1, True))
    monkeypatch.setattr(south_gate, "read_vehicle_pose", driving_pose)
    monkeypatch.setattr(south_gate, "south_gate_landmark_position", lambda _: None)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_, **__: None)

    assert await south_gate._read_gate_pose(game, true_position) == (None, 331.1, True)

    assert not driving_pose.await_args.kwargs["motion_only"] and not game.gate_motion_only
    assert not south_gate._gate_location_confirmed(game, false_gate_fix)


@pytest.mark.asyncio
async def test_gate_retreat_uses_parked_map_when_minimap_fix_is_only_estimated(monkeypatch):
    game = _make_fake_game()
    post = ((.521, routes.GATE[1] - .003), 0.)
    cleared = ((.521, routes.GATE[1] + .042), 0.)

    async def read(game, point, **kwargs):
        game.gate_pose_estimated = kwargs.get("check_road", False)
        return *cleared, True

    locate = AsyncMock(return_value=cleared)
    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    alignment = []
    assert await south_gate._recover_gate_line(game, *post, alignment) == cleared
    locate.assert_awaited_once_with(game, phase="alignment")
    assert alignment[0]["position_source"] == "alignment_map"


@pytest.mark.asyncio
async def test_round197_clear_line_on_stopped_map_ends_reverse(monkeypatch):
    game = _make_fake_game()
    aligned = ((.5106, 1.0426), 3.)
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=((.514, 1.038), 4.)))
    monkeypatch.setattr(south_gate, "_gate_map_fix", AsyncMock(return_value=aligned))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    reverse = AsyncMock()
    monkeypatch.setattr(south_gate, "_back_away", reverse)
    assert await south_gate._recover_gate_line(game, (.514, 1.038), 344., []) == aligned
    reverse.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_retreat_uses_measured_motion_when_riding_the_left_pillar(monkeypatch):
    game = _make_fake_game()
    stopped = (.50190, .97873)
    heading = 333.43
    lagged = ((.5011, .9821), heading)
    centered = ((.521, 1.032), 359.)
    observed_time = 0.
    active_reads = 0

    async def sample(game, point, **kwargs):
        nonlocal observed_time, active_reads
        active_reads += 1
        game.gate_speed_band = "1-9"
        if active_reads == 1:
            return *lagged, True
        if active_reads == 2:
            observed_time = 2.40
            raise TimeoutError
        observed_time = 3.10
        return *centered, True

    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "_read_gate_pose", sample)
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[lagged, centered]))
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: observed_time, time_ns=south_gate.time.time_ns))
    alignment = []

    assert await south_gate._recover_gate_line(game, stopped, heading, alignment) == centered

    assert alignment[0]["position_source"] == "relative" and alignment[0]["steer"] is None
    assert alignment[0]["to"] == lagged[0]
    assert alignment[1]["steer"] is None
    assert alignment[1]["position_source"] == "relative" and len(alignment) == 2
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mirror", [1., -1.])
async def test_gate_wall_restage_steers_away_then_back_toward_the_doorway(monkeypatch, mirror):
    game = _make_fake_game()
    origin = routes.GATE[0]
    wall = (origin + .04512 * mirror, routes.GATE[1] + .025)
    away = ((origin + .030 * mirror, wall[1] + .028), (27. * mirror) % 360.)
    recovered = ((origin + .023 * mirror, wall[1] + .039), (-8. * mirror) % 360.)
    locate = AsyncMock()
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(side_effect=[(*away, True), (*recovered, True)]))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[away, recovered]))
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    # A real stopped frame confirmed the second small movement. Its angle is
    # within the road steering range but it still cannot launch from this depth.
    monkeypatch.setattr(south_gate, "_doorway_heading_error", lambda *_: 0.)
    alignment = []
    side = south_gate._wall_restage_side(wall, 1.)

    assert await south_gate._recover_gate_line(game, wall, 1., alignment, wall_side=side) == recovered

    assert side == ("a" if mirror > 0 else "d")
    assert game.browser.input.key_downs == (["a", "s", "d", "s"] if mirror > 0 else ["d", "s", "a", "s"])
    assert [move["to"] for move in alignment] == [away[0], recovered[0]]
    assert brake.await_count == 2
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [
    ((.520, 1.0478591117), 358.),
    ((.519, 1.07827), 359.),  # Aligned farther down the run-up.
])
async def test_gate_road_approach_hands_an_existing_northbound_line_straight_to_parking(monkeypatch, start):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    from math import radians, tan

    inside_y = .96369776
    inside = ((start[0][0] + (start[0][1] - inside_y) * tan(radians(start[1])), inside_y), start[1])
    locate = AsyncMock(return_value=start)
    stop = AsyncMock()
    park = AsyncMock(return_value=(workflow.parking.TARGET, 0., []))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: start)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(*inside, True)))
    monkeypatch.setattr(south_gate, "_stop_for_parking", stop)
    monkeypatch.setattr(south_gate, "align_parking", park)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["crossing"]["from"] == start[0]
    assert result["crossing"]["launch_heading"] == start[1]
    assert result["crossing"]["position_source"] == "minimap"
    assert result["gate"] == workflow.parking.TARGET and not result["alignment"]
    assert not game.browser.input.key_downs and game.browser.input.key_ups == ["w"]
    locate.assert_awaited_once_with(game)
    stop.assert_not_awaited()
    park.assert_awaited_once_with(game, tracked_pose=inside)


@pytest.mark.asyncio
@pytest.mark.parametrize(("position", "crossed"), [((.512, .946), True), ((.54384, 1.07827), False)])
async def test_gate_recovers_from_real_map_after_exhausted_minimap_without_counting_the_outside(monkeypatch, position, crossed):
    game = _make_fake_game()
    game.gate_map_phase = "driving"
    game.gate_map_reads = {"entry": 1}
    game.gate_entry_anchored = True
    game.gate_motion_only = True
    launch = ((.519, 1.07827), 359.)
    heading = 359.
    callback = Mock()
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    async def read_map(game):
        assert game.gate_map_phase == "recovery"
        game.gate_map_reads["recovery"] = 1
        game.last_parked_world_map = (south_gate.time.monotonic(), position, game.frame.return_value)
        return position, heading

    locate = AsyncMock(side_effect=read_map)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)

    point, yaw, crossing, moves = await south_gate._align_and_cross(game, initial_pose=launch, on_crossing=callback)

    assert (point, yaw, not moves) == (position, heading, True)
    assert game.gate_map_reads == {"entry": 1, "recovery": 1}
    assert not game.browser.input.key_downs and not game.browser.input.held_log
    assert game.browser.input.key_ups == ["w"]
    locate.assert_awaited_once_with(game)
    if crossed:
        assert crossing["position_source"] == "recovery_map" and crossing["map_evidence"] == "evidence.png"
        callback.assert_called_once_with(crossing)
    else:
        assert crossing is None
        callback.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", [(.512, .946), (.54384, 1.07827)])
async def test_gate_road_loss_uses_one_stopped_recovery_map(monkeypatch, recovery):
    game = _make_fake_game()
    launch = (.54384, 1.07827)
    game.gate_entry_anchored = True
    game.gate_map_phase = "driving"
    game.gate_map_reads = {"entry": 1}
    measurements = AsyncMock(return_value=(None, None, True))
    locate = AsyncMock(return_value=(recovery, 343.78))
    brake = AsyncMock()
    steps = Mock()
    steps.attach_mock(brake, "brake")
    steps.attach_mock(locate, "map")
    monkeypatch.setattr(south_gate, "_read_gate_pose", measurements)
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    assert await south_gate._gate_road_pose(game, launch) == (recovery, 343.78, True)

    assert measurements.await_count == 4
    assert steps.mock_calls == [call.brake(game, "Space"), call.map(game, phase="recovery")]
    assert game.gate_pose_relocated and game.gate_pose_source == "recovery_map"
    assert game.gate_speed_band == "zero"


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [
    ((.5334066, 1.0821104), 341.565),
    ((.5400, 1.3584), 331.1),  # Round 146 entrance road about .373 south of the gate.
    ((.242565, 1.676957), 118.),  # Round 147 stopped during the paved-road turn.
])
async def test_gate_reposition_resumes_the_access_road_from_the_first_map(monkeypatch, start):
    game = _make_fake_game()
    clear_line = ((.520, 1.0478591117), 358.)
    inside = ((.51706, .96369776), clear_line[1])  # Straight ahead at 358°.
    assert not south_gate._has_gate_line(*start)
    phases = []

    async def read_map(game):
        phases.append(game.gate_map_phase)
        return start if game.gate_map_phase == "road" else clear_line

    locate = AsyncMock(side_effect=read_map)
    async def confirm_gate_on_the_road(game, previous):
        assert not game.gate_motion_only
        game.gate_doorway_hint = south_gate.time.monotonic(), clear_line[0]
        return *clear_line, True

    road = AsyncMock(side_effect=confirm_gate_on_the_road)
    recover = AsyncMock()
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", road)
    monkeypatch.setattr(south_gate, "_recover_gate_line", recover)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(*inside, True)))
    monkeypatch.setattr(south_gate, "_stop_for_parking", AsyncMock())
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True, reposition_gate=True)

    assert result["crossing"]["from"] == clear_line[0] and result["stopped"]
    assert game.gate_entry_fix["position"] == clear_line[0] and game.gate_entry_fix["heading"] == clear_line[1]
    assert phases == ["road", "entry"]
    drive_ticks = int(start[0][1] > routes.GATE[1] + south_gate.GATE_ENTRY_CALIBRATION_DEPTH)
    assert road.await_count == drive_ticks
    recover.assert_not_awaited()
    assert game.browser.input.key_downs == ["w"] * drive_ticks
    assert game.browser.input.key_ups == ["w"] * (drive_ticks + 1)


@pytest.mark.asyncio
async def test_gate_reposition_rejoins_from_measured_point_outside_the_old_road_rectangle(monkeypatch):
    game = _make_fake_game()
    point = (.751, 1.400)
    locate = AsyncMock(return_value=(point, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    tick = AsyncMock(side_effect=RuntimeError("driving from the measured map"))
    monkeypatch.setattr(south_gate, "_gate_road_pose", tick)

    with pytest.raises(RuntimeError, match="driving from the measured map"):
        await south_gate.drive_to_camp_gate(game, just_boarded=True, reposition_gate=True)

    locate.assert_awaited_once_with(game)
    tick.assert_awaited_once_with(game, point)
    assert "w" in game.browser.input.key_downs


@pytest.mark.parametrize("frozen", [False, True])
async def test_lost_position_outside_both_road_bounds_resumes_from_new_map(monkeypatch, frozen):
    game = _make_fake_game()
    game.gate_map_phase = "driving"
    previous = (.105, 1.794)
    actual = (.101, 1.808), 180.
    monkeypatch.setattr(south_gate, "_road_fix_frozen", lambda *_: frozen)
    monkeypatch.setattr(south_gate, "_read_gate_pose",
                        AsyncMock(return_value=(previous if frozen else None, 180., True)))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    map_fix = AsyncMock(return_value=actual)
    monkeypatch.setattr(south_gate, "_gate_map_fix", map_fix)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    assert await south_gate._gate_road_pose(game, previous) == (*actual, True)
    assert game.gate_pose_relocated and game.gate_pose_source == "road_relocated"
    map_fix.assert_awaited_once_with(game, phase="road")


async def test_road_timeout_requires_stalled_maps_after_a_rejoin_and_renews_while_advancing(monkeypatch):
    game = _make_fake_game()
    start = (.32, 1.52)
    closest = (.37, 1.38)
    samples = iter([((.32, 1.46), 70.), ((.35, 1.41), 70.), (closest, 70.),
                    (closest, 116.), (closest, 116.)])
    clock = 0.
    async def drive(game, previous):
        nonlocal clock
        point, elapsed = next(samples)
        clock += elapsed
        game.gate_speed_band = "10-19"
        return point, 15., True

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 15.))
    monkeypatch.setattr(south_gate, "_gate_road_pose", drive)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    parked_at = []
    async def parked_map(game, *, phase):
        assert phase == "alignment"
        parked_at.append(clock)
        return closest, 15.
    monkeypatch.setattr(south_gate, "_gate_map_fix", parked_map)
    with pytest.raises(TaskError) as error:
        await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert error.value.code == "overworld_v2_gate_approach_timeout"
    assert parked_at == [140., 326., 442.]  # Tower waypoint, then two stalled-map checks.


@pytest.mark.asyncio
async def test_gate_road_map_cannot_skip_entry_calibration_before_right_wall_restage(monkeypatch):
    game = _make_fake_game()
    road_start = ((.46467, 1.67117), 0.)
    wall = ((.5552, .9887), 355.8)
    clear_line = ((.519, routes.GATE[1] + .054), 0.)
    inside = ((.51706, .96369776), clear_line[1])  # Straight ahead at 358°.
    events = []

    async def read_map(game):
        events.append(game.gate_map_phase)
        return road_start if game.gate_map_phase == "road" else wall

    async def reach_end_of_road(game, point):
        assert point == road_start[0]
        game.gate_doorway_hint = south_gate.time.monotonic(), wall[0]
        return *wall, True

    async def recover(game, point, heading, alignment, *, wall_side):
        assert (point, heading) == wall
        assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
        events.append(wall_side)
        alignment.append({"from": point, "steer": wall_side})
        return clear_line

    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", read_map)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", reach_end_of_road)
    monkeypatch.setattr(south_gate, "_recover_gate_line", recover)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(*inside, True)))
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True, reposition_gate=True)

    assert events == ["road", "entry", "a"]
    assert result["gate_entry_fix"]["position"] == wall[0]
    assert result["alignment"][0]["from"] == wall[0] and result["crossing"]["from"] == clear_line[0]


@pytest.mark.asyncio
async def test_gate_brakes_for_sustained_fast_turn_and_resumes_throttle_after_road_relocation(monkeypatch):
    game = _make_fake_game()
    start = ((.166, 1.60), 246.)
    relocated = ((.331, 1.704), 106.)
    clear_line = ((.520, 1.0478591117), 358.)
    inside = ((.51072182, .96369776), clear_line[1])
    samples = iter([((*start, True), "20+"), ((*start, True), "20+"),
                    ((*relocated, True), "zero"), ((*clear_line, True), "zero")])

    async def feedback(game, point):
        reading, speed = next(samples)
        game.gate_speed_band = speed
        if reading[0] == relocated[0]:
            game.gate_pose_relocated = True
            game.gate_entry_anchored = True
        if reading[0] == clear_line[0]:
            game.gate_motion_only = True
        return reading

    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: start)
    monkeypatch.setattr(south_gate, "_gate_road_pose", feedback)
    crossing = {"to": inside[0], "position_source": "minimap"}
    monkeypatch.setattr(south_gate, "_align_and_cross", AsyncMock(return_value=(*inside, crossing, [])))
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["stopped"] and ("Space", .20) in game.browser.input.held_log
    assert sorted(game.browser.input.key_downs) == sorted(game.browser.input.key_ups) == ["w", "w"]
    assert result["fixes"][2]["point"] == relocated[0]
    assert result["fixes"][2]["position_source"] == "road_relocated"


@pytest.mark.asyncio
async def test_gate_recovers_after_measured_stall_then_confirms_full_clearance(monkeypatch):
    game = _make_fake_game()
    game.gate_speed_band = "zero"
    launch = ((.521, routes.GATE[1] + .054), 0.)
    inside = ((.521, .961), 1.)
    clock = 0.
    recover = AsyncMock(return_value=launch)
    callback = Mock()

    async def read(game, *args, **kwargs):
        nonlocal clock
        clock += .5
        return *(inside if recover.await_count else launch), True

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    monkeypatch.setattr(south_gate, "_recover_gate_line", recover)
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(side_effect=[launch, inside]))
    monkeypatch.setattr(south_gate, "_stopped_post_correction", AsyncMock(return_value=None))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    point, heading, crossing, _ = await south_gate._align_and_cross(game, initial_pose=launch, on_crossing=callback)
    assert (point, heading) == inside
    assert crossing["whole_car_heading"] == 1. and crossing["clearance_evidence"]
    assert crossing["from"] == launch[0] and crossing["to"] == inside[0]
    assert not game.browser.input.key_downs
    recover.assert_awaited_once()
    callback.assert_called_once_with(crossing)


@pytest.mark.asyncio
async def test_gate_approach_with_no_clear_line_keeps_road_control(monkeypatch):
    game = _make_fake_game()
    pose = ((.543, 1.048), 0.)
    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)

    assert await south_gate._align_and_cross(game, initial_pose=pose) == (*pose, None, [])
    locate.assert_not_awaited()
    game.browser.input.key_down.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [(.701, 1.001), (.550, routes.GATE[1] - .03)])
async def test_south_gate_releases_throttle_and_reports_unconfirmed_crossing(monkeypatch, stopped):
    game = _make_fake_game()
    launch = ((.521, 1.029), 0.)
    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(side_effect=[(launch[0], 0., False), (stopped, 0., True)]))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(stopped, 45.)))
    crossing = Mock()
    with pytest.raises(TaskError, match="未确认整车通过南门") as error:
        await south_gate._align_and_cross(game, initial_pose=launch, on_crossing=crossing)

    assert error.value.code == "overworld_v2_gate_crossing_unconfirmed"
    assert error.value.details["position"] == list(stopped)
    assert not game.browser.input.held_log
    assert game.browser.input.key_ups == ["w"] and not game.browser.input.key_downs
    game.browser.input.release.assert_awaited()
    crossing.assert_not_called()
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [None, "camp-doorstep-20261222-52", "camp-doorstep-20261231-53", "camp-doorstep-20270101-54"])
async def test_diagnostics_rejects_old_checkpoint_before_reading_position(monkeypatch, revision):
    game = _make_fake_game()
    locate = AsyncMock()
    monkeypatch.setattr(workflow, "vehicle_map_fix", locate)
    with pytest.raises(ValueError, match="路线预览"):
        await workflow.survey(game, {"stage": "driving", "execute": True, "start": "patrol_checkpoint",
                                     "route_revision": revision,
                                     "leg_index": 8, "waypoint_index": 2, "back_out": True})
    locate.assert_not_awaited()


@pytest.mark.parametrize("revision", [None, "camp-doorstep-20261222-52", "camp-doorstep-20261231-53", "camp-doorstep-20270101-54"])
def test_journal_restarts_only_legacy_unfinished_routes(revision):
    game = _make_fake_game()
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5)
    journal = workflow.OverworldV2Journal(game, config)
    complete = {"finished": "route", "visited_legs": ["旧线"]}
    journal.daily["rounds"] = [complete]
    assert journal.current_round(1) is None
    assert workflow.report(journal, workflow.OverworldV2Defaults(), "already_done")["completed_legs"] == 0
    journal.daily["rounds"] = [complete, {"finished": False, "stage": "driving", "position": [0., 0.],
                                           "route_revision": revision, "patrol_photos": ["old"], "telemetry": {"leg": 17},
                                           "materials": {"甲硬币": 48},
                                           "visited_legs": ["旧线"], "stuck_recoveries": 3}]
    reopened = journal.current_round(2)
    assert reopened == {"finished": False, "stage": "init", "visited_legs": [], "stuck_recoveries": 0,
                        "materials": {"甲硬币": 48},
                        "route_revision": routes.DEMO_CIRCUIT_REVISION}
    assert journal.daily["rounds"][0] == complete


@pytest.mark.asyncio
async def test_gate_parks_to_relocalize_when_marker_masks_nearby_position(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    start = (routes.GATE[0] + .028, routes.GATE[1] + .175)
    estimated_position = (routes.GATE[0] + .028, routes.GATE[1] + .078)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")

    async def estimated_pose(game, previous):
        game.gate_pose_estimated = True
        return estimated_position, 342., True

    crossing = {"position_source": "minimap", "to": routes.INNER_FORK}
    alignment = AsyncMock(return_value=(routes.INNER_FORK, 0., crossing, []))
    mapped = ((.519, routes.GATE[1] + .075), 0.)
    locate = AsyncMock(return_value=mapped)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", estimated_pose)
    monkeypatch.setattr(south_gate, "_align_and_cross", alignment)
    monkeypatch.setattr(south_gate, "_stop_for_parking", AsyncMock())
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))

    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]
    alignment.assert_awaited_once_with(game, initial_pose=mapped, blocked=False, on_crossing=None)
    locate.assert_awaited_once_with(game)
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]


@pytest.mark.asyncio
@pytest.mark.parametrize("minimap_reads_full", [False, True])
async def test_gate_road_approach_continues_centered_partial_entry_before_parking(monkeypatch, minimap_reads_full):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    x = workflow.parking.TARGET[0]
    y = routes.GATE[1]
    approach = (.512, y + .175)
    partial = ((x, y - .006), 0.)
    inside = ((x, .935), 0.)
    locate = AsyncMock(return_value=partial)
    stop = AsyncMock()
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (approach, 0.))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")
    perceived = inside if minimap_reads_full else partial
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(return_value=(*perceived, True)))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    samples = [(*partial, True)] * int(minimap_reads_full) + [(*inside, True)] * 3
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(side_effect=samples))
    monkeypatch.setattr(south_gate, "_stop_for_parking", stop)
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["crossing"]["to"] == inside[0] and result["stopped"]
    assert result["alignment"] == []
    assert "s" not in game.browser.input.key_downs
    stop.assert_not_awaited()
    locate.assert_awaited_once_with(game)


@pytest.mark.asyncio
@pytest.mark.parametrize("obstacle", [False, True])
async def test_west_connector_stall_reanchors_before_attempting_to_reverse(monkeypatch, obstacle):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    connector = routes.build_route()[1]
    leg = replace(connector, points=connector.points[:2])
    localize = AsyncMock(return_value=(leg.start, 15.))
    reverse = AsyncMock()

    async def read(game, **kwargs):
        cleared = localize.await_count and (not obstacle or reverse.await_count)
        return (leg.end, 15., True) if cleared else (leg.start, 15., True)

    monkeypatch.setattr(driving, "read_vehicle_pose", read)
    monkeypatch.setattr(driving, "relocalize_patrol", localize)
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    result = await driving.cruise_leg(game, leg, initial_heading=15.)
    assert result.position == leg.end and result.completed
    localize.assert_awaited_once_with(game, parked=True)
    if obstacle:
        reverse.assert_awaited_once()
        assert reverse.await_args.kwargs["reverse_sec"] == .90
        assert reverse.await_args.kwargs["steer_while_reversing"]
    else:
        reverse.assert_not_awaited()



def test_contact_near_tents_keeps_the_gate_as_destination():
    for position in ((.20536615, 1.50164187), (.345, 1.52)):
        target = departure.direct_gate_target(position)
        assert target[0] == routes.GATE[0] and target[1] < position[1]


def test_first_round_recovery_prefers_gate_side_of_the_obstruction():
    stopped = (.259, 1.4642)
    side, escape = south_gate._recovery_course(stopped, 349.7, departure.direct_gate_target(stopped),
                                               stopped, {"obstacle": stopped, "side": "d", "cleared": True})
    assert side == "d" and escape[0] > stopped[0] and escape[1] < stopped[1]


def test_same_contact_after_failed_detour_tries_the_other_side():
    stopped = (.259, 1.4642)
    previous = {"obstacle": stopped, "side": "d", "cleared": False}
    side, detour = south_gate._recovery_course(stopped, 349.7, departure.direct_gate_target(stopped),
                                               stopped, previous)
    assert side == "a" and detour[0] < stopped[0]


async def test_moving_phase_never_opens_a_parked_map_for_failure_capture(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)

    @vehicle_control.limit_gate_map_reads
    async def drive(game):
        game.gate_map_reads.update(entry=1, final=1)
        assert await vehicle_control._capture_parked_failure_map(game, "failure", (.52, .93)) == (None, None)
        await vehicle_control.vehicle_map_fix(game)

    with pytest.raises(TaskError) as failure:
        await drive(game)
    assert failure.value.code == "overworld_v2_gate_map_limit"
    assert failure.value.details["gate_map_reads"] == {"entry": 1, "final": 1}
    assert game.gate_map_phase is None
    game.press.assert_not_awaited()


async def test_road_relocalization_leaves_gate_entry_map_available():
    game = _make_fake_game()
    game.gate_map_reads = {"road": 1}
    game.gate_map_phase = "entry"
    game.press.side_effect = RuntimeError("entry map requested")
    with pytest.raises(RuntimeError, match="entry map requested"):
        await vehicle_control.vehicle_map_fix(game)
    game.press.assert_awaited_once_with("m", settle=.5)
    assert game.gate_map_reads == {"road": 1, "entry": 1}


async def test_entry_map_resolves_camp_and_vehicle_after_reframing_in_the_same_opening(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    game.gate_map_reads = {}
    game.gate_map_phase = "entry"
    partial, wide = game.frame.return_value, SimpleNamespace(pixels=_blank_frame())
    game.frame.side_effect = [partial, wide]
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: True)
    monkeypatch.setattr(overworld_patrol, "direction_marker", lambda pixels, point: False)
    monkeypatch.setattr(overworld_patrol, "camp_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "centered_road_map_fix", Mock(return_value=((.561, 1.358), 0.)))
    monkeypatch.setattr(
        vehicle_control, "south_gate_map_fix",
        lambda pixels, **kwargs: ((.546, 1.044), 0.) if pixels is wide.pixels else None,
    )

    assert await vehicle_control.vehicle_map_fix(game) == ((.546, 1.044), 0.)
    assert [call.args[0] for call in game.press.await_args_list] == ["m", "Escape"]
    game.tap.assert_awaited_once_with(.05, .369, settle=.58)
    assert game.last_parked_world_map[2] is wide
    assert game.gate_map_reads == {"entry": 1}
    vehicle_control.centered_road_map_fix.assert_not_called()


@pytest.mark.parametrize("phase", ["recovery", "alignment", "final", "final_verify"])
async def test_stopped_map_requests_can_reobserve_a_previously_read_phase(phase):
    game = _make_fake_game()
    game.gate_map_reads = {phase: 2}
    game.gate_map_phase = phase
    game.press.side_effect = RuntimeError("opening map")
    with pytest.raises(RuntimeError, match="opening map"):
        await vehicle_control.vehicle_map_fix(game)
    game.press.assert_awaited_once_with("m", settle=.5)
    assert game.gate_map_reads[phase] == 3


async def test_gate_precision_ten_independent_rounds(monkeypatch, tmp_path):
    import json

    game = _make_fake_game()
    game.ctx.artifact_dir = tmp_path
    results = [dict(attempt=i, report=f"round-{i}.json", boarded=True, gate_measurement={
        "position": [i * .001, .959], "position_error": i * .001,
        "heading_error": i * .5, "passed": i <= 8,
    }) for i in range(1, 11)]
    attempt = AsyncMock(side_effect=results)
    monkeypatch.setattr(workflow, "acceptance_round", attempt)
    cmd = dict(stage="accept_boarding", execute=True, rounds=10, gate_only=True, measure_gate=True)
    report = await workflow.survey(game, cmd)
    assert attempt.await_count == 10
    attempts = [call.args[1] for call in attempt.await_args_list]
    assert [item["gate_batch_round"] for item in attempts] == list(range(1, 11))
    assert len({item["gate_batch"] for item in attempts}) == 1
    assert report["gate_precision"] == pytest.approx(dict(requested=10, measured=10, passed=8,
        max_position_error=.010, max_heading_error=5., max_pair_distance=.009))
    saved = json.loads((tmp_path / report["gate_batch_report"]).read_text(encoding="utf-8"))
    assert saved["longest_streak"] == 8
    assert saved["rounds"][-1]["report"] == "round-10.json"
    assert saved["rounds"][-1]["position_error"] == .010
    with pytest.raises(ValueError):
        await workflow.survey(game, {**cmd, "hold_at_gate": True})
    attempt.reset_mock(side_effect=True)
    attempt.side_effect = results[:5]
    handoff = await workflow.survey(game, {**cmd, "rounds": 5, "hold_last_at_gate": True})
    assert handoff["gate_precision"]["passed"] == 5
    assert [call.args[1]["hold_at_gate"] for call in attempt.await_args_list] == [False] * 4 + [True]
    assert attempt.await_args.args[1]["gate_batch"] != attempts[0]["gate_batch"]


@pytest.mark.parametrize(("step", "absolute", "expected", "image_level"), [
    ((-.009, .002), None, (.33777, 1.60013), 99),  # Farther east on the same road.
    (None, ((.355, 1.604), 277.59), (.355, 1.604), 99),
    (None, None, (.34677, 1.59813), 55),
])
async def test_resumed_gate_controller_preserves_the_position_and_minimap_pair(
        monkeypatch, step, absolute, expected, image_level):
    initial, moving = (np.full((1080, 1920, 3), level, np.uint8) for level in (55, 99))
    game = _make_fake_game(moving)
    pose = (.34677, 1.59813), 257.2
    game.gate_launch_anchor = vehicle_control.launch_reference(initial, pose)
    def measured_step(before, after):
        assert np.all(before == 55) and np.all(after == 99)
        return step

    reads = 0
    async def next_read(game, previous):
        nonlocal reads
        reads += 1
        assert previous == pytest.approx(expected)
        assert np.all(game.gate_previous_mini == image_level)
        if reads == 1 and absolute is None and step is None:
            game.gate_pose_estimated = True
            return previous, 238., True
        raise RuntimeError("observed road control")

    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "arrow", lambda *_: np.deg2rad(277.59))
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: absolute)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(south_gate, "_checkpoint_motion", measured_step)
    monkeypatch.setattr(south_gate, "_gate_road_pose", next_read)
    with pytest.raises(RuntimeError, match="observed road control"):
        await south_gate.drive_to_camp_gate(game, just_boarded=True)


async def test_round200_saves_the_first_stationary_scene_before_reversing(monkeypatch):
    game = _make_fake_game()
    point, heading = (.286043, 1.611739), 108.4
    clock = 0.

    async def stopped(game, previous):
        nonlocal clock
        clock += .55
        game.gate_speed_band = "zero"
        return point, heading, True

    async def reverse(game, obstacle, yaw, *, clearance_needed):
        assert clearance_needed == .030
        assert obstacle == point and yaw == heading
        game.capture_evidence.assert_awaited_once()
        label, = game.capture_evidence.await_args.args
        assert label.startswith("police_road_stall_")
        assert game.capture_evidence.await_args.kwargs == {"fresh": False, "required": True}
        assert [fix.get("stall_evidence") for fix in game.gate_approach_fixes].count("evidence.png") == 1
        raise RuntimeError("reverse starts")

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (point, heading))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", stopped)
    monkeypatch.setattr(south_gate, "_back_away", reverse)
    with pytest.raises(RuntimeError, match="reverse starts"):
        await south_gate.drive_to_camp_gate(game, just_boarded=True)


async def test_visible_cruiser_after_scan_continues_without_background_motion(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: -.0039)
    monkeypatch.setattr(workflow, "find_cruiser", lambda _: SimpleNamespace(center=(.3711,.5745)))
    assert await workflow._scan_road_sector(game, _blank_frame(), -1) is game.frame.return_value
    assert game.police_car_after_scan.center == (.3711, .5745)
    game.browser.input.release.assert_not_awaited()


@pytest.mark.parametrize("result", ["fixed", "still_clipped", "no_meter", "stale"])
async def test_patrol_reopens_clipped_map_only_after_a_fresh_zero_meter(monkeypatch, result):
    from cloud_nte.game.modules.overworld import overworld_patrol

    game = _make_fake_game()
    wide = game.current
    clipped = SimpleNamespace(pixels=np.full_like(wide.pixels, 17))
    meter = SimpleNamespace(pixels=np.full_like(wide.pixels, 23), stale=result == "stale")
    parked = SimpleNamespace(pixels=np.full_like(wide.pixels, 38))
    reopened = parked if result == "fixed" else clipped
    confirmed = result in ("fixed", "still_clipped")
    game.frame.side_effect = [wide, clipped, clipped] + ([meter, reopened, reopened] if confirmed else [meter] * 4)
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: pixels is not meter.pixels)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter",
                        lambda pixels: pixels is meter.pixels and result != "no_meter")
    # The stationary field test yielded this plausible but biased wide-map fix.
    fallback = Mock(return_value=((.502, .216), 0.))
    monkeypatch.setattr(vehicle_control, "centered_road_map_fix", fallback)
    monkeypatch.setattr(overworld_patrol, "direction_marker",
                        lambda pixels, center: pixels is clipped.pixels and center == (960, 150))
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix",
                        lambda pixels: ((.542, .181), math.radians(242.)) if pixels is parked.pixels else None)
    if result == "fixed":
        fix = await vehicle_control.vehicle_map_fix(game)
        assert fix[0] == (.542, .181) and fix[1] == pytest.approx(242.)
        assert game.last_parked_world_map[2] is parked
    else:
        with pytest.raises(TaskError) as error:
            await vehicle_control.vehicle_map_fix(game)
        assert error.value.code == "overworld_v2_vehicle_map_unknown"
    fallback.assert_not_called()
    game.drag.assert_not_awaited()
    assert [c.args[0] for c in game.press.await_args_list] == ["m", "Escape"] * (2 if confirmed else 1)
    assert game.vehicle_map_opens == (2 if confirmed else 1) and not game.vehicle_map_visible


async def test_patrol_keeps_the_saved_zoom_but_waits_for_a_stable_parked_map(monkeypatch):
    game = _make_fake_game()
    first = game.current
    first.pixels[400:422, 95] = 245
    moving = SimpleNamespace(pixels=first.pixels.copy())
    moving.pixels[100:920, 220:1500] = 40
    stable = SimpleNamespace(pixels=first.pixels.copy())
    game.frame.side_effect = [first, moving, stable, stable]
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda pixels: True)
    fix = Mock(return_value=((.813, .251), math.radians(99.)))
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix", fix)

    point, heading = await vehicle_control.vehicle_map_fix(game)
    assert point == (.813, .251) and heading == pytest.approx(99.)
    game.tap.assert_not_awaited()
    fix.assert_called_once_with(stable.pixels)
    assert game.frame.await_count == 4
    assert game.last_parked_world_map[2] is stable
    assert not game.vehicle_map_visible


@pytest.mark.parametrize("zoomed_ok", [True, False])
async def test_patrol_defers_wide_registration_until_zoom_fails(monkeypatch, zoomed_ok):
    game = _make_fake_game()
    wide = game.current
    zoom = SimpleNamespace(pixels=_blank_frame())
    game.frame.side_effect = [wide, zoom, zoom]
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "map_zoom_controls", lambda _: True)
    fallback = Mock(return_value=((.3, .6), math.pi / 2))
    monkeypatch.setattr(vehicle_control, "centered_road_map_fix", fallback)
    zoom_fix = Mock(return_value=((.305, .61), 0.) if zoomed_ok else None)
    monkeypatch.setattr(vehicle_control, "_world_map_vehicle_fix", zoom_fix)

    fix = await vehicle_control.vehicle_map_fix(game)
    assert fix == (((.305, .61), 0.) if zoomed_ok else ((.3, .6), 90.))
    zoom_fix.assert_called_once_with(zoom.pixels)
    if zoomed_ok:
        fallback.assert_not_called()
    else:
        fallback.assert_called_once_with(wide.pixels)
    assert game.last_parked_world_map[2] is (zoom if zoomed_ok else wide)
    assert game.vehicle_map_opens == 1 and game.vehicle_map_visible is False


@pytest.mark.parametrize("condition", ["phone", "stale", "same_frame", "changed", "ambiguous", "account", "no_video"])
async def test_clock_retries_only_an_unchanged_phone_after_a_lost_click(condition):
    game = _make_fake_game()
    app = TextHit("时间系统", .99, .929, .631, .06, .03)
    menu = [app, TextHit("环期赏令", .97, .93, .49, .06, .03)]
    game.current.video_frames = 70
    game.frame.return_value = SimpleNamespace(stale=condition == "stale", video_frames=70 if condition == "same_frame" else 144)
    missed = TaskError("game_page_not_recognized", "未打开")
    lost = TaskError("no_video", "断流")
    game.wait_text.side_effect = [lost if condition == "no_video" else missed, missed]
    if condition == "changed":
        menu = [app]
    if condition == "ambiguous":
        menu.append(app)
    notice = [TextHit("账号已在其他设备登录，此客户端被强制下线", .97, .5, .5, .4, .04)]
    game.texts.side_effect = lambda region, **kw: menu if region == workflow.PHONE_MENU_ROI else (
        notice if condition == "account" else [])
    with pytest.raises(TaskError) as error:
        await workflow._open_camp_clock(game, app)
    assert error.value.code == {"account": "account_in_use", "no_video": "no_video"}.get(
        condition, "game_page_not_recognized")
    assert game.tap.await_count == game.wait_text.await_count == (2 if condition == "phone" else 1)
    game.press.assert_not_awaited()


@pytest.mark.parametrize("stale", [False, True])
async def test_daylight_phone_shortcut_requires_a_fresh_field_before_escape(monkeypatch, stale):
    game = _make_fake_game()
    game.current.stale = False
    fresh = SimpleNamespace(pixels=_blank_frame(), stale=stale)
    game.frame.return_value = fresh
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    clock = TextHit("时间系统", .99, .93, .631, .06, .03)
    game.texts.return_value = [TextHit("12:00", .99, .5, .44, .1, .03)]

    async def find(label, region, **kwargs):
        if label == "时间系统" and region == (.865, .56, .12, .14) and kwargs["fresh"]:
            return clock
        if label in ("确认", "晴"):
            return TextHit(label, .99, .85, .90, .08, .03)
        return None

    game.find.side_effect = find
    game.wait_text.return_value = clock
    result = await workflow.stage_set_camp_time(game, daylight=True)
    assert result["observed_time"] == [12, 0] and result["confirmed"]
    if stale:
        game.press.assert_not_awaited()
        game.phone.assert_awaited_once()
    else:
        game.press.assert_awaited_once_with("Escape", settle=.5)
        game.phone.assert_not_awaited()
    assert game.tap.await_args_list[0].args == pytest.approx((.93, .571))


@pytest.mark.parametrize("locked_again", [False, True])
async def test_daylight_only_retries_an_explicit_quest_time_lock_once(monkeypatch, locked_again):
    game = _make_fake_game()
    game.current.stale = False
    monkeypatch.setattr(workflow, "field_hud", lambda _: False)
    close = AsyncMock()
    clear = AsyncMock()
    monkeypatch.setattr(workflow, "_close_camp_clock", close)
    monkeypatch.setattr(workflow, "clear_quest", clear)
    game.find.side_effect = lambda label, *a, **kw: TextHit(label, .99, .9, .63, .06, .03)
    game.texts.side_effect = [[], [] if locked_again else [TextHit("12:00", .99, .5, .44, .1, .03)]]
    if locked_again:
        with pytest.raises(TaskError, match="任务追踪仍锁定"):
            await workflow.stage_set_camp_time(game, daylight=True)
        assert close.await_count == 1
        assert game.tap.await_count == 2  # only the two weather selections
    else:
        result = await workflow.stage_set_camp_time(game, daylight=True)
        assert result["observed_time"] == [12, 0] and result["confirmed"]
        assert close.await_count == 2
        assert game.tap.await_count == 3  # weather twice, one confirmation
    assert close.await_args_list[0].kwargs == {"confirmed": False}
    clear.assert_awaited_once_with(game)
    game.drag.assert_not_awaited()


@pytest.mark.parametrize("after_sweep", ["12:00", "11:59", "15:00"])
async def test_daylight_reads_the_result_of_one_sweep_before_correcting(monkeypatch, after_sweep):
    game = _make_fake_game()
    game.current.stale = False
    game.frame.return_value.stale = False
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    sweep = AsyncMock()
    monkeypatch.setattr(workflow, "_drag_clock_to_noon", sweep)
    game.find.side_effect = lambda label, *a, **kw: TextHit(label, .99, .9, .63, .06, .03)
    game.texts.side_effect = [[TextHit(value, .99, .5, .44, .1, .03)]
                              for value in ("15:00", after_sweep, "12:00")]
    result = await workflow.stage_set_camp_time(game, daylight=True)
    sweep.assert_awaited_once_with(game, 15.)
    assert game.drag.await_count == int(after_sweep != "12:00")
    assert result["observed_time"] == [12, 0] and result["confirmed"]


@pytest.mark.parametrize("interrupt", [False, True])
async def test_long_clock_sweep_stays_on_rim_and_releases_the_mouse(monkeypatch, interrupt):
    game = _make_fake_game()
    game.checkpoint = AsyncMock()
    mouse = AsyncMock()
    bounds = {"x": 10., "y": 20., "width": 1920., "height": 1080.}
    video = SimpleNamespace(bounding_box=AsyncMock(return_value=bounds))
    game.browser.page = SimpleNamespace(locator=Mock(return_value=video), mouse=mouse)
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    if interrupt:
        mouse.move.side_effect = [None, asyncio.CancelledError()]
        with pytest.raises(asyncio.CancelledError):
            await workflow._drag_clock_to_noon(game, 15.)
    else:
        await workflow._drag_clock_to_noon(game, 15.)
        points = [call.args for call in mouse.move.await_args_list]
        center = (970., 527.6)
        assert all(abs(math.dist(p, center) - 240.) < .01 for p in points)
        assert points[-1] == pytest.approx((971., 287.6))
        assert all(0. < routes.angle_diff_deg(routes.bearing_deg(center, b), routes.bearing_deg(center, a)) < 9.
                   for a, b in zip(points, points[1:]))
    mouse.down.assert_awaited_once()
    mouse.up.assert_awaited_once()
    assert game.current is None


async def test_tutorial_falls_back_to_the_full_list_if_first_row_is_missing(monkeypatch):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    game = _tutorial_game(_TUTORIAL_CONFIRM, [], [])
    tab, go, *scenes = list(game.texts.side_effect)
    game.texts.side_effect = [tab, [], go, *scenes]
    result = await workflow.stage_clear_wanted_via_tutorial(game)
    assert result["wanted_cleared"]
    assert game.texts.await_args_list[2] == call(workflow.F1_TUTORIAL_LIST_ROI, fresh=True)
    assert game.tap.await_args_list[1].args == (go[0].x, go[0].y)
