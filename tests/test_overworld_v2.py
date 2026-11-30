from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import numpy as np
import pytest

from cloud_nte.game.common.results import StepResult
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules import overworld_v2
from cloud_nte.game.modules.overworld_v2 import driving, departure, south_gate, vehicle_control, routes, vision, workflow
from cloud_nte.runtime.browser import TaskError


def _blank_frame(width: int = 1920, height: int = 1080) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def test_sunlit_north_slope_dashboard_still_reports_zero():
    from pathlib import Path

    import cv2

    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / "north_slope_zero_meter.png"
    frame = _blank_frame()
    frame[944:998, 900:1040] = cv2.imread(str(fixture))

    assert vision.cruiser_speed_band(frame) == "zero"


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
    frame[143:174, 137:176] = cv2.imread(str(fixture))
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


def test_wanted_star_detector_zero_vs_one_star():
    # Zero stars: dark gray unlit star contour must NOT trigger wanted state.
    zero_frame = _blank_frame()
    zero_frame[210:235, 190:215] = (120, 120, 120)
    zero_state = vision.detect_wanted_state(zero_frame)
    assert not zero_state.active
    assert zero_state.stars == 0

    # One star: glowing cyan star & badge in minimap wanted rim + optional banner.
    one_frame = _blank_frame()
    one_frame[249:277, 145:177] = (240, 220, 20)
    one_frame[250:268, 205:224] = (240, 220, 20)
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


@pytest.mark.asyncio
async def test_patrol_pauses_once_for_a_confirmed_enemy_bar(monkeypatch):
    game = _make_fake_game()
    brake, sleep = AsyncMock(), AsyncMock()
    monkeypatch.setattr(driving, "_brake_to_rest", brake)
    monkeypatch.setattr(driving.asyncio, "sleep", sleep)
    game.patrol_enemy_streak = 1
    assert not await driving._pause_for_enemy_bar(game)

    game.patrol_enemy_streak = 2
    assert await driving._pause_for_enemy_bar(game)
    assert not await driving._pause_for_enemy_bar(game)
    brake.assert_awaited_once_with(game, "Space")
    sleep.assert_awaited_once_with(4.)


def test_patrol_enemy_bar_ignores_its_tail_lights_and_unbacked_red_shapes():
    import cv2

    from cloud_nte.game.modules.overworld.overworld_combat import SCENE, enemy_anchor

    pixels = np.full((1080, 1920, 3), 30, np.uint8)
    # The old detector sees the bright adjacent strips in the left brake light.
    pixels[796:800, 740:756] = (30, 40, 220)
    pixels[796:800, 760:786] = (30, 40, 220)
    x, y, width, height, out_width, out_height = SCENE
    scene = cv2.resize(pixels[y:y+height, x:x+width], (out_width, out_height), interpolation=cv2.INTER_AREA)
    assert enemy_anchor(scene) == pytest.approx(.39, abs=.004)
    assert vehicle_control.patrol_enemy_bar(pixels) is None

    pixels[306:312, 496:574] = (30, 40, 220)
    assert vehicle_control.patrol_enemy_bar(pixels) is None


def test_patrol_enemy_bar_keeps_a_segmented_health_track_outside_the_cruiser():
    pixels = np.full((1080, 1920, 3), 100, np.uint8)
    pixels[310:328, 498:586] = 30
    pixels[316:322, 500:522] = (30, 40, 220)
    pixels[316:322, 528:550] = (30, 40, 220)
    pixels[316:322, 556:578] = (30, 40, 220)

    assert .26 <= vehicle_control.patrol_enemy_bar(pixels) <= .30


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
    world_map = SimpleNamespace(pixels=np.full_like(parked.pixels, 32), width=1920, height=1080)
    frames = [parked, parked, world_map] if first_m_missed else [parked, world_map]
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


def test_repeated_stall_on_gate_approach_passes_on_the_other_side():
    obstacle = (.4846, 1.2441)
    after_reverse = (.482, 1.282)
    target = south_gate._approach_target(after_reverse, False)
    side, detour = south_gate._recovery_course(after_reverse, 19., target, obstacle, None)
    assert side == "d" and detour is None

    side, detour = south_gate._recovery_course(after_reverse, 20., target, obstacle, ((.481, 1.245), side))
    assert side == "a"
    assert detour[0] < obstacle[0] and detour[1] < obstacle[1]

    wall = (.565, 1.012)
    _, detour = south_gate._recovery_course((.565, 1.059), 20., routes.GATE, wall, (wall, "d"))
    assert detour is None


@pytest.mark.asyncio
async def test_round97_launch_passes_west_of_pylon_only_for_an_intersecting_line(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    launch = (.4366011617, 1.7040851888)
    assert south_gate._pylon_bypass((.38, 1.65)) is None
    assert south_gate._pylon_bypass((.49, 1.39)) is None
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

    assert result["fixes"][0]["target"] == south_gate.WEST_OF_PYLON
    assert result["fixes"][0]["steer"] == "a"
    assert result["fixes"][1]["target"] == departure.access_road_target((.397, 1.398))


def test_northeast_bridge_approach_steers_back_into_forward_lane():
    start, corner, approach = routes.build_route()[4].points[:3]
    car = (.854, .264)
    aim = driving.lane_aim(car, start, corner, outgoing=approach, heading=162.)

    assert routes.segment_progress(aim, corner, approach)["deviation"] < .001
    assert aim[1] > car[1]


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
async def test_gate_stops_without_opening_map_when_the_entry_anchor_is_already_spent(monkeypatch):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_map_reads = {"entry": 1}
    brake = AsyncMock()
    locate = AsyncMock()
    fallback = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(None, 200., True)))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_recover_stopped_road_pose", fallback)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    position = (.242565, 1.676957)

    with pytest.raises(TaskError) as error:
        await south_gate._gate_road_pose(game, position)

    assert error.value.code == "overworld_v2_gate_pose_lost"
    assert "w" in game.browser.input.key_ups
    brake.assert_awaited_once_with(game, "Space")
    fallback.assert_awaited_once_with(game, position)
    locate.assert_not_awaited()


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
    assert game.click_text.await_args_list[0].args[0] == "时间系统"
    assert game.click_text.await_args_list[1].args[0] == "确认"



@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["对话", "配合调查", "驾驶", "夜鸮队长"])
async def test_free_start_requires_specific_feiniao_before_first_attack(monkeypatch, text):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "select_canhong", AsyncMock())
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
    monkeypatch.setattr(workflow, "select_canhong", AsyncMock())
    attack = AsyncMock()
    monkeypatch.setattr(basic_attack, "basic_attack", attack)
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=lambda _: _blank_frame(275,290))),
                             close=AsyncMock(), set_extra_regions=lambda *a, **kw: None)
    monkeypatch.setattr(combat_capture, "VideoTileSource", lambda *a, **kw: source)
    monkeypatch.setattr(workflow, "wanted_from_corner", lambda _: SimpleNamespace(
        stars=1, active=attack.await_count >= 2))
    monkeypatch.setattr(workflow, "melee_offset", lambda *a: (20, 0) if lose_target else None)
    monkeypatch.setattr(workflow, "road_geometry", lambda _: (75., 6.))
    result = await workflow.stage_trigger_wanted(game, from_parking=False)
    assert result["stars"] == 1 and result["jump_attacks"] == 2
    assert bool(result["endpoint_corrections"]) == lose_target
    assert game.browser.input.held_log[-1][0] == "a"
    assert game.browser.input.key_downs == game.browser.input.key_ups
    source.close.assert_awaited_once()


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
    game.police_star_at = time.monotonic() - 14.7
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
async def test_stealth_uses_g_on_the_road_without_crossing_or_turning(monkeypatch):
    game = _make_fake_game()
    import time
    game.police_star_at = time.monotonic() - 14.7
    game.police_road_at = time.monotonic() - 3.
    monkeypatch.setattr(workflow, "find_cruiser", lambda *args: None)
    game.texts.side_effect = AssertionError("按 G 前不读取警察交互")
    monkeypatch.setattr(workflow, "read_party_vitality", lambda _: SimpleNamespace(active_slot=1, is_wiped=False))
    monkeypatch.setattr(workflow, "detect_wanted_state", lambda _: SimpleNamespace(active=True))
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    result = await workflow.stage_observe_stealth(game)
    assert result["g_count"] == 1 and game.police_g_at > 0
    assert 15.0 <= result["star_to_g_seconds"] < 15.4
    assert 3.0 <= result["wait_seconds"] < 3.7
    assert result["search_camera"] == "third_person"
    assert [call.args[0] for call in game.press.await_args_list] == []
    assert game.browser.input.held_log == [("g", .08)]
    turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_camera_stall_does_not_keep_turning(monkeypatch):
    game = _make_fake_game()
    turn = AsyncMock()
    monkeypatch.setattr(workflow, "_turn_camera_deg", turn)
    with pytest.raises(TaskError, match="扫视后未确认"):
        await workflow._scan_road_sector(game, _blank_frame(), -1)
    turn.assert_awaited_once_with(game, -30)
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
    turn.assert_awaited_once_with(game, 30)


def test_scenery_shift_distinguishes_yaw_from_a_static_frame():
    pixels = np.random.default_rng(7).integers(0, 256, (432, 768, 3), dtype=np.uint8)
    assert vision.scenery_shift(pixels, pixels) == 0
    assert vision.scenery_shift(pixels, np.roll(pixels, -85, axis=1)) == pytest.approx(-85/768, abs=.01)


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
    import cv2
    from pathlib import Path
    fixtures = Path(__file__).parent / "fixtures" / "overworld_v2"
    road = cv2.resize(cv2.imread(str(fixtures/"patrol_left_edge.jpg")), (1920, 1080))
    door = cv2.resize(cv2.imread(str(fixtures/"drive_off_camera.jpg")), (1920, 1080))
    assert vision.patrol_indicator_side(road) == -1
    assert not vision.selected_drive_row(road)
    assert vision.selected_drive_row(door)


def test_stationary_road_and_obstacle_do_not_count_as_forward_motion():
    import cv2
    from pathlib import Path
    from cloud_nte.game.modules.overworld_v2.motion import walking_expansion
    frame = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2/patrol_left_edge.jpg"))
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
    import cv2
    from pathlib import Path
    frame = _blank_frame()
    marker = cv2.imread(str(Path(vision.__file__).resolve().parents[2] / "assets" / "police_patrol_indicator.png"))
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


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["none", "own", "second_car"])
async def test_clipped_driver_row_after_close_approach(monkeypatch, conflict):
    import cv2
    from pathlib import Path
    game = _make_fake_game()
    car = vision.PoliceCarDetection((.51,.59), (.31,.43,.40,.32), 0., .128, .95, 0, 0, 0)
    other = vision.PoliceCarDetection((.15,.59), (.05,.43,.20,.32), 0., .064, .90, 0, 0, 0)
    fixture = Path(__file__).parent/"fixtures/overworld_v2/drive_off_camera.jpg"
    last = SimpleNamespace(pixels=cv2.resize(cv2.imread(str(fixture)), (1920, 1080)))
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
@pytest.mark.parametrize(("heading", "steer"), [(255, "a"), (90, "a")])
async def test_camp_launch_accelerates_and_turns_toward_first_road_point(monkeypatch, heading, steer):
    game = _make_fake_game()
    point = (.267, 1.587)
    monkeypatch.setattr(departure, "_roadside_pose", lambda pixels: (point, heading))
    monkeypatch.setattr(vehicle_control.asyncio, "sleep", AsyncMock())
    telemetry = await departure.start_toward_camp(game, _blank_frame())
    assert telemetry["target"] == routes.SOUTH_APPROACH[0]
    assert game.gate_departure_turn_south == (heading == 255)
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    assert game.browser.input.held_log[0][0] == steer
    assert 0 < game.browser.input.held_log[0][1] <= .65


@pytest.mark.asyncio
async def test_camp_launch_waits_for_position_if_minimap_fix_missing(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(departure, "_roadside_pose", lambda pixels: None)
    assert await departure.start_toward_camp(game, _blank_frame()) is None
    game.browser.input.key_down.assert_not_awaited()


@pytest.mark.asyncio
async def test_f1_tutorial_star_clear_and_failure_check(monkeypatch):
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    clear_frame = _blank_frame()
    game = _make_fake_game(clear_frame)
    game.texts = AsyncMock(
        side_effect=[
            [TextHit("角色教学", 0.96, 0.50, 0.18, 0.10, 0.03)],
            [TextHit("前往", 0.96, 0.68, 0.28, 0.06, 0.03)],
            [TextHit("确认退出教学", 0.92, 0.5, 0.4, 0.2, 0.03), TextHit("确认", 0.96, 0.58, 0.62, 0.06, 0.03)],
            [],  # banner_hits after return (0 stars)
        ]
    )
    res = await workflow.stage_clear_wanted_via_tutorial(game)
    assert res["wanted_cleared"] is True
    assert res["stars"] == 0
    assert [c.args[0] for c in game.press.await_args_list] == ["F1", "Escape"]

    # Still 1 star after exiting -> must raise TaskError.
    dirty_frame = _blank_frame()
    dirty_frame[250:276, 148:175] = (225, 190, 25)
    dirty_frame[249:268, 201:228] = (225, 190, 25)
    game_dirty = _make_fake_game(dirty_frame)
    game_dirty.texts = AsyncMock(
        side_effect=[
            [TextHit("角色教学", 0.96, 0.50, 0.18, 0.10, 0.03)],
            [TextHit("前往", 0.96, 0.68, 0.28, 0.06, 0.03)],
            [TextHit("退出", 0.92, 0.5, 0.4, 0.2, 0.03), TextHit("确认", 0.96, 0.58, 0.62, 0.06, 0.03)],
            [],
        ]
    )
    with pytest.raises(TaskError) as exc_info:
        await workflow.stage_clear_wanted_via_tutorial(game_dirty)
    assert exc_info.value.code == "overworld_v2_wanted_not_cleared"


@pytest.mark.asyncio
async def test_full_run_and_survey_entrypoints(monkeypatch):
    monkeypatch.setattr(workflow, "stage_prepare", AsyncMock(return_value={"party": {"slot": 1}, "phone": "active"}))
    monkeypatch.setattr(workflow, "stage_flag_and_camp", AsyncMock(return_value={"flag_tracked": True, "popup_handled": True}))
    monkeypatch.setattr(workflow, "stage_set_camp_time", AsyncMock(return_value={"target_hour": 10, "confirmed": True}))
    monkeypatch.setattr(workflow, "stage_trigger_wanted", AsyncMock(return_value={"method": "npc_attack", "stars": 1}))
    monkeypatch.setattr(workflow, "stage_observe_stealth", AsyncMock(return_value={"g_count": 1}))
    monkeypatch.setattr(workflow, "stage_board_police_car", AsyncMock(return_value={"boarded": True}))
    monkeypatch.setattr(
        workflow,
        "stage_drive_to_gate_and_patrol",
        AsyncMock(return_value={"legs_completed": 14, "total_pulses": 120, "stuck_recoveries": 0}),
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

    result = await overworld_v2.run(game, config)
    assert isinstance(result, StepResult)
    assert result.status == "succeeded"
    assert result.verified is True
    assert result.details["wanted_method"] == "npc_attack"
    assert result.details["total_legs"] == len(routes.MAIN_ROUTE)
    assert game.ctx.persisted  # persisted to overworld_v2 period
    kind, key, _ = game.ctx.persisted[-1]
    assert kind == "overworld_v2"
    assert key.startswith("v2:")

    # Survey plan & sample stage
    plan = await overworld_v2.survey(None, {"stage": "plan", "include_northwest": True})
    assert plan["total_legs"] == len(routes.MAIN_ROUTE)
    assert plan["route_revision"] == routes.ROUTE_REVISION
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
async def test_stage_prepare_recovers_from_detention_and_skips_redundant_teleport(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=True))
    leave_mock = AsyncMock(return_value={"released": True, "fine": 30000, "phone": "active"})
    monkeypatch.setattr(detention, "leave_detention", leave_mock)
    monkeypatch.setattr(workflow, "clear_quest", AsyncMock())
    monkeypatch.setattr(workflow, "prepare_combat_party", AsyncMock(return_value={"slot": 1, "members": ["残虹"]}))
    monkeypatch.setattr(workflow, "select_canhong", AsyncMock())
    phone_mock = AsyncMock(return_value="active")
    monkeypatch.setattr(workflow, "phone_gate", phone_mock)

    game = _make_fake_game()
    res = await workflow.stage_prepare(game)
    assert res["detention"]["fine"] == 30000
    assert res["party"]["slot"] == 1
    assert res["arrival"] == "演训场南侧电话亭"
    leave_mock.assert_awaited_once_with(game, teleport=True)
    phone_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_stage_prepare_cancels_revive_prompt_and_teleports_before_switching(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import detention

    game = _make_fake_game()
    game.find.side_effect = [TextHit("使用复活道具", .98, .5, .23, .1, .02), None]
    monkeypatch.setattr(detention, "detention_entry", AsyncMock(return_value=False))
    monkeypatch.setattr(workflow, "clear_quest", AsyncMock())
    sequence = Mock()
    sequence.attach_mock(game.click_text, "cancel")
    sequence.teleport = AsyncMock(return_value="active")
    sequence.party = AsyncMock(return_value={"slot": 1, "members": ["残虹"]})
    sequence.switch = AsyncMock()
    monkeypatch.setattr(workflow, "phone_gate", sequence.teleport)
    monkeypatch.setattr(workflow, "verify_canhong_party", sequence.party)
    monkeypatch.setattr(workflow, "select_canhong", sequence.switch)

    result = await workflow.stage_prepare(game)

    assert result["arrival"] == "演训场南侧电话亭"
    assert sequence.mock_calls == [call.cancel("取消", (.18, .58, .36, .22), timeout=4),
                                   call.teleport(game, teleport=True), call.party(game), call.switch(game)]


@pytest.mark.asyncio
async def test_time_10am_sync_drags_slider_clockwise_when_current_hour_differs(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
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
    game.tap.assert_not_awaited()
    game.wait_text.assert_not_awaited()
    game.wait_map.assert_not_awaited()


@pytest.mark.asyncio
async def test_acquired_car_losing_pose_clears_wanted_and_keeps_drive_error(monkeypatch):
    game = _make_fake_game()
    failure = TaskError("overworld_v2_gate_pose_lost", "公路失位")
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(side_effect=failure))
    monkeypatch.setattr(workflow, "police_driver_meter", lambda frame: True)
    clear = AsyncMock(return_value={"wanted_cleared": True, "stars": 0})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError) as raised:
        await workflow.drive_gate_with_recovery(game, just_boarded=True)
    assert raised.value is failure and failure.details["recovery"]["wanted_cleared"]
    clear.assert_awaited_once_with(game, from_driver=True)
    game.browser.input.release.assert_awaited()


@pytest.mark.asyncio
async def test_gate_acceptance_stops_batch_without_recovery_on_forced_logout(monkeypatch, tmp_path):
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
                                     "gate_only": True, "continue_on_failure": True})

    assert (error.value.code, error.value.status) == ("account_in_use", "waiting_login")
    receipt = json.loads((tmp_path / error.value.details["report"]).read_text(encoding="utf-8"))
    assert receipt["stage"] == "gate_failed" and receipt["boarded"]
    assert receipt["failure"] == {"code": "account_in_use", "status": "waiting_login"}
    park.assert_awaited_once()
    tutorial.assert_not_awaited()
    detention_entry.assert_not_awaited()
    game.capture_evidence.assert_not_awaited()
    game.browser.input.release.assert_awaited()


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
    trial = AsyncMock(return_value={"wanted_cleared":True,"stars":0})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", trial)
    first = await workflow.acceptance_round(game, {"clear_wanted":True})
    trial.assert_awaited_once_with(game, from_driver=True)
    assert first["zero_star_evidence"] and first["tutorial"]["stars"] == 0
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
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", AsyncMock(return_value={"legs_completed":14}))
    with pytest.raises(TaskError):
        await workflow.acceptance_round(game, {"patrol":True})
    receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
    assert receipt["boarded"] and receipt["consecutive"] == 2 and receipt["evidence"] == "driver.png"
    assert receipt["gate"]["stopped"] and receipt["patrol_route"]["legs_completed"] == 14
    park.reset_mock()
    workflow.stage_clear_wanted_via_tutorial.reset_mock()
    parked = await workflow.acceptance_round(game, {"gate_only": True, "hold_at_gate": True})
    assert park.await_count == 1 and park.await_args.kwargs["just_boarded"] is True
    workflow.stage_clear_wanted_via_tutorial.assert_not_awaited()
    assert parked["stage"] == "gate_stopped" and parked["gate"]["evidence"] == "fork.png"

    from cloud_nte.game.modules.overworld_v2 import parking, recording
    park.return_value.update(gate=parking.TARGET, heading=0., map_evidence="final-stop.png",
                             crossing={"evidence": "gate.png"})
    monkeypatch.setattr(recording, "confirm_zero", AsyncMock())
    monkeypatch.setattr(recording, "parked_pose", AsyncMock())
    measured = await workflow.acceptance_round(game, {"gate_only": True, "measure_gate": True, "hold_at_gate": True})
    assert measured["gate_measurement"]["passed"]
    assert measured["gate_measurement"]["map_evidence"] == "final-stop.png"
    recording.parked_pose.assert_not_awaited()
    recording.confirm_zero.assert_awaited_once_with(game)

    async def overshoot(game, *, just_boarded, on_crossing):
        on_crossing({"at": workflow.time.monotonic(), "evidence": "crossing.png"})
        raise TaskError("overworld_v2_fork_overshot", "车身已过门，未在岔口停稳")

    park.side_effect = overshoot
    with pytest.raises(TaskError, match="未在岔口停稳"):
        await workflow.acceptance_round(game, {"gate_only": True})
    receipt = json.loads(sorted(tmp_path.glob("*.json"))[-1].read_text("utf-8"))
    assert receipt["stage"] == "gate_failed" and not receipt["gate"]["stopped"]
    assert receipt["gate"]["crossing"]["evidence"] == "crossing.png"
    assert receipt["milestones_utc_epoch"]["gate"] > 0

    # A patrol can be under target while the complete task takes longer.
    now = 10.

    async def prepare(_game):
        nonlocal now
        now += 240.
        return {"phone": "active"}

    async def patrol(*_args, **_kwargs):
        nonlocal now
        now += 1050.
        return {"legs_completed": 13, "within_twenty_minutes": True, "patrol_seconds": 1050.}

    park.side_effect = None
    monkeypatch.setattr(workflow, "time", SimpleNamespace(monotonic=lambda: now, time=workflow.time.time,
                                                          time_ns=workflow.time.time_ns))
    monkeypatch.setattr(workflow, "stage_prepare", prepare)
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", patrol)
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", trial)
    full = await workflow.acceptance_round(game, {"patrol": True})
    assert full["round_seconds"] == 1290.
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
    import cv2
    from pathlib import Path
    frame = _blank_frame()
    sample = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2/police_driver_prompt.png"))
    frame[515:661,1090:1340] = sample
    assert vision.selected_drive_row(frame)
    # Keep both option labels and the highlight, but move the F badge to the passenger row.
    key = frame[535:580,1090:1145].copy()
    frame[535:580,1090:1145] = 0
    assert vision.selected_drive_row(frame)
    frame[598:643,1090:1145] = key
    assert not vision.selected_drive_row(frame)

@pytest.mark.asyncio
async def test_fixed_walk_reaches_wanted_check_without_interaction_ocr(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(workflow, "field_hud", lambda _: True)
    monkeypatch.setattr(workflow, "select_canhong", AsyncMock())
    named = TextHit("飞鸟", .98, .62, .55, .06, .03)
    game.texts.side_effect = [[], [named]]
    monkeypatch.setattr(workflow, "_read_wanted_frame", AsyncMock(return_value=(True, 1, _blank_frame())))
    with pytest.raises(TaskError) as exc:
        await workflow.stage_trigger_wanted(game)
    assert exc.value.code == "overworld_v2_already_wanted"
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    assert game.browser.input.held_log == [("Space", .08)] * 3 + list(workflow.CAMP_WALK[1:])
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
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: ((2., 2.), 0.))
    with pytest.raises(TaskError) as error:
        await south_gate.drive_to_camp_gate(game, just_boarded=True)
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
@pytest.mark.parametrize(("pose", "mode", "steer"), [
    (((.267, 1.587), 257.), "rolling", "a"),
    (((.573, 1.52043), 352.84), "rolling", "a"),
    (((.573, 1.52043), 175.), "rolling", "d"),
    (((.59358, .98759), 320.), "wall", None),
])
async def test_last_door_attempt_uses_minimap_before_forward_launch_or_gate_handoff(monkeypatch, pose, mode, steer):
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
    result = await workflow._approach_police_car(game, attempts=range(1, 2), to_camp=True)
    game.press.assert_awaited_once_with("f", settle=0)
    assert result["departure_mode"] == mode and result["police_lock"]
    assert result["reverse_seconds"] == 0 and result["reverse"] is None
    assert game.gate_launch_anchor[0] == pose
    if steer:
        assert events == ["F", "meter", "minimap", "down_w", f"hold_{steer}", "up_w",
                          "capture", "capture", "capture"]
        assert result["f_to_throttle"] >= 0
        assert result["camp_departure"]["point"] == pose[0]
        assert abs(result["camp_departure"]["turn"]) >= 65.
    else:
        assert events == ["F", "meter", "minimap", "capture", "capture"]
        assert result["f_to_throttle"] is None
        assert result["camp_departure"] is None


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
    import cv2
    frame = _blank_frame()
    fragment = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2/police_driver_prompt.png"))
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
    import cv2
    from pathlib import Path
    frame = _blank_frame()
    frame[944:998,900:1040] = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2" / f"speed_{speed}.png"))
    assert bool(vision.positive_police_speed(frame)) == (speed == "003")
    frame[944:998,997:1040] = 0
    assert not vision.positive_police_speed(frame)

@pytest.mark.asyncio
@pytest.mark.parametrize("show_drive", [False, True])
async def test_locked_rear_corner_walks_forward_or_boards_after_30_seconds(monkeypatch, show_drive):
    import cv2
    import itertools
    from pathlib import Path
    root = Path(__file__).parent / "fixtures/overworld_v2"
    frame = _blank_frame()
    frame[488:968,180:892] = cv2.resize(cv2.imread(str(root / "rear_cruiser.jpg")), (712,480))
    if show_drive:
        frame[435:750,1095:1310] = cv2.imread(str(root / "rear_highlight_tile.png"))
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

def test_gate_line_crossed_between_round_57_fixes():
    assert south_gate._crossed_south_gate((.531946, .987629), (.463698, .854792))
    assert not south_gate._crossed_south_gate((.531946, 1.02), (.530685, .994846))
    assert not south_gate._crossed_south_gate((.30, 1.01), (.30, .93))
    x, y = routes.GATE
    assert not south_gate._crossed_south_gate((x, y + .02), (x, y))
    assert south_gate._crossed_south_gate((x, y), (x, y - .01))


def test_round66_zoomed_out_map_can_launch_toward_gate():
    from pathlib import Path
    import cv2
    import math
    frame = _blank_frame()
    patch = Path(__file__).parent / "fixtures" / "overworld_v2" / "round66_gate_flag_arrow.png"
    frame[315:595, 835:1100] = cv2.imread(str(patch))
    point, heading = vision.centered_road_map_fix(frame)
    assert point == pytest.approx((.4025, 1.7442), abs=.01)
    delta = routes.angle_diff_deg(routes.bearing_deg(point, routes.GATE), math.degrees(heading))
    assert 0 < delta < departure.GATE_ALIGN_DEGREES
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
    assert departure.departure_mode(point, heading) == "rolling"
    assert departure.departure_mode((routes.GATE[0], routes.GATE[1] + .045), 0.) == "direct"
    assert departure.departure_mode((.59358, .98759), 320) == "wall"
    assert departure.departure_mode((.45, .98759), 40) == "wall"
    assert departure.departure_mode((.5913, 1.5192), 4) == "rolling"
    assert departure.departure_mode((.3643, 1.5987), 277) == "rolling"


@pytest.mark.asyncio
@pytest.mark.parametrize(("backward", "expected"), [(True, 2), (False, 6)])
async def test_obstacle_reverse_ends_at_clearance_or_three_seconds(monkeypatch, backward, expected):
    game = _make_fake_game()
    origin = (.580, 1.201)
    sign = 1 if backward else -1
    samples = iter((origin[0], origin[1] + sign * n * .012) for n in range(1, 7))
    monkeypatch.setattr(south_gate, "vehicle_landmark_fix", lambda _: next(samples))
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    await south_gate._back_away(game, origin, 0.)
    assert game.browser.input.held_log == [("s", .5)] * expected
    brake.assert_awaited_once_with(game, "Space")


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
@pytest.mark.parametrize("samples", [1, 2])
async def test_gate_keeps_north_to_complete_clearance_before_parking_handoff(monkeypatch, samples):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    x = workflow.parking.TARGET[0]
    approach = (x, routes.GATE[1] + .054)
    shallow = (x, routes.GATE[1] - .008)
    cleared = (x, routes.GATE[1] - workflow.parking.GATE_INSIDE_DEPTH - .001)
    crossing = {"to": shallow}
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (approach, 359.))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=(approach, 359.)))
    monkeypatch.setattr(south_gate, "_stopped_gate_pose", AsyncMock(return_value=(cleared, 359.)))
    monkeypatch.setattr(south_gate, "_align_and_cross", AsyncMock(return_value=(shallow, 359., crossing, [])))
    poses = [((x, cleared[1] + .005), 359., True)] if samples == 2 else []
    poses.append((cleared, 359., True))
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=poses))
    stop = AsyncMock()
    gas = AsyncMock()
    monkeypatch.setattr(south_gate, "_stop_for_parking", stop)
    monkeypatch.setattr(south_gate, "pulse_throttle", gas)
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert gas.await_args_list == [call(game, .90, 0, steer_key=None, steer_seconds=0.)] * samples
    stop.assert_awaited_once_with(game, cleared, 359.)
    assert result["crossing"] == crossing
    assert result["fixes"][-1]["target"] == workflow.parking.TARGET
    assert result["fixes"][-1]["steer"] is None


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
    assert south_gate._has_gate_line((.53106, 1.01954), 343.78)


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
async def test_gate_retreat_models_bounded_motion_when_riding_the_left_pillar(monkeypatch):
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

    assert alignment[0]["position_source"] == "odometry" and alignment[0]["steer"] is None
    assert alignment[0]["to"][1] >= routes.GATE[1] + .020
    assert alignment[1]["steer"] in ("a", "d")
    assert alignment[1]["position_source"] == "relative" and len(alignment) == 2
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mirror", [1., -1.])
async def test_gate_wall_restage_steers_away_then_back_toward_the_doorway(monkeypatch, mirror):
    game = _make_fake_game()
    origin = routes.GATE[0]
    wall = (origin + .04512 * mirror, 1.10015)
    away = ((origin + .030 * mirror, 1.128), (27. * mirror) % 360.)
    recovered = ((origin + .023 * mirror, 1.139), (-8. * mirror) % 360.)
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
@pytest.mark.parametrize("launch", [
    ((.521, routes.GATE[1] + .054), 0.),
    ((.5437113922, 1.0478591117), 338.7226584),  # Previously verified angled line.
])
@pytest.mark.parametrize("crossing_band", ["10-19", "20+"])
async def test_south_gate_uses_existing_clear_line_without_opening_the_map(monkeypatch, launch, crossing_band):
    game = _make_fake_game()
    ctl = game.browser.input
    game.gate_entry_anchored = True
    inside = ((.518, .961), launch[1])
    before_rear_clearance = ((.522, routes.GATE[1] - .006), launch[1])
    locate = AsyncMock()
    brake = AsyncMock()
    recover = AsyncMock()
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_recover_gate_line", recover)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    fixes = iter([before_rear_clearance, inside, inside])

    async def sample(game, **kwargs):
        fix = next(fixes)
        assert kwargs["motion_only"]
        if kwargs["use_drive_help"]:
            pytest.fail("unexpected OCR before gate clearance")
        if ctl.key_ups:
            brake.assert_awaited_once_with(game, "Space")
        else:
            brake.assert_not_awaited()
        game.gate_speed_band = crossing_band if fix == before_rear_clearance else "20+"
        return *fix, True

    monkeypatch.setattr(south_gate, "read_vehicle_pose", sample)
    on_crossing = Mock()
    point, heading, crossing, alignment = await south_gate._align_and_cross(
        game, initial_pose=launch, on_crossing=on_crossing,
    )

    assert (point, heading) == inside and not alignment
    assert crossing["from"] == launch[0] and crossing["to"] == inside[0]
    assert crossing["launch_heading"] == launch[1]
    assert crossing["position_source"] == "minimap" and crossing["speed_evidence"]
    assert crossing["speed_band"] == crossing_band and crossing["fastest_speed_band"] == "20+"
    assert crossing["fast_entry_verified"] is (crossing_band == "20+")
    locate.assert_not_awaited()
    recover.assert_not_awaited()
    on_crossing.assert_called_once_with(crossing)
    assert ctl.key_downs == ctl.key_ups == ["w"] and not ctl.held_log


@pytest.mark.asyncio
@pytest.mark.parametrize(("launch", "samples"), [
    (((.5062512, 1.0504738), 10.50), [
        (.62, (.507, 1.047)), (1.1, (.509, 1.034)), (1.7, (.512, 1.017)),
        (2.3, (.515, 1.005)), (2.80, (.518, .990)), (3.08, None), (3.50, (.522, .962)),
    ]),
    (((.5155163, 1.0021807), 355.84), [
        (.67, None), (.95, (.515, .996)), (1.70, (.514, .982)),
        (2.44, (.512, .966)), (3.05, (.511, .943)),
    ]),
])
async def test_gate_bench_keeps_w_through_visual_progress_until_full_clearance(monkeypatch, launch, samples):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_speed_band = "zero"
    ctl = game.browser.input
    observed_time = 0.

    class SimulatedThrottleWindow:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    window = SimulatedThrottleWindow()

    def timeout(seconds):
        window.deadline = observed_time + seconds
        return window

    reads = iter(samples)

    async def read(game, **kwargs):
        nonlocal observed_time
        assert kwargs["motion_only"]
        if ctl.key_ups:
            return samples[-1][1], launch[1], True
        observed_time, point = next(reads)
        if observed_time > window.deadline:
            pytest.fail(f"W ended at {window.deadline:.2f} before the full clearance sample")
        game.gate_speed_band = "10-19"
        return point, launch[1] if point else None, True

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: observed_time, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate.asyncio, "timeout", timeout)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", read)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)

    point, _, crossing, alignment = await south_gate._align_and_cross(game, initial_pose=launch)

    assert crossing["position_source"] == "minimap" and not alignment
    assert point[1] < routes.GATE[1] - workflow.parking.GATE_INSIDE_DEPTH
    assert window.deadline == south_gate.GATE_RUNUP_MAX_SECONDS
    assert [segment["mode"] for segment in crossing["motion"]] == ["power", "coast", "brake"]
    ctl.key_down.assert_awaited_once_with("w")
    ctl.key_up.assert_awaited_once_with("w")
    locate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [
    ((.5437113922, 1.0478591117), 338.7226584),
    ((.54384, 1.07827), 343.78),  # Round 149, outside the old radial trigger.
])
async def test_gate_road_approach_hands_an_existing_angled_line_straight_to_parking(monkeypatch, start):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    inside = ((.51072182, .96369776), start[1])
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
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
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
    launch = ((.54384, 1.07827), 343.78)
    heading = 343.78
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
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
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
    clear_line = ((.5437113922, 1.0478591117), 338.7226584)
    inside = ((.51072182, .96369776), clear_line[1])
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
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"] * (drive_ticks + 1)


@pytest.mark.asyncio
async def test_gate_reposition_rejects_a_start_outside_the_access_road(monkeypatch):
    game = _make_fake_game()
    point = (.751, 1.400)
    locate = AsyncMock(return_value=(point, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())

    with pytest.raises(TaskError) as error:
        await south_gate.drive_to_camp_gate(game, just_boarded=True, reposition_gate=True)

    assert error.value.code == "overworld_v2_gate_reposition_area"
    locate.assert_awaited_once_with(game)
    game.browser.input.key_down.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_road_map_cannot_skip_entry_calibration_before_right_wall_restage(monkeypatch):
    game = _make_fake_game()
    road_start = ((.46467, 1.67117), 0.)
    wall = ((.56454, 1.10015), 1.)
    clear_line = ((.5437113922, 1.0478591117), 338.7226584)
    inside = ((.51072182, .96369776), clear_line[1])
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
    start = ((.242565, 1.676957), 246.)
    relocated = ((.331, 1.704), 106.)
    clear_line = ((.5437113922, 1.0478591117), 338.7226584)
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
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w", "w"]
    assert result["fixes"][2]["point"] == relocated[0]
    assert result["fixes"][2]["position_source"] == "road_relocated"


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [
    ((.5155490022, 1.0098509598), 319.9392),  # Round 138 stopped map.
    ((.521, routes.GATE[1] - .006), 0.),
])
async def test_gate_reverses_from_relative_pose_only_after_confirmed_stall(monkeypatch, stopped):
    game = _make_fake_game()
    game.gate_entry_anchored = True
    game.gate_speed_band = "zero"
    ctl = game.browser.input
    launch = ((.521, routes.GATE[1] + .054), 0.)
    retreat = ((.519, routes.GATE[1] + .041), 0.)
    inside = ((.521, .935), 0.)
    locate = AsyncMock()
    brake = AsyncMock()
    on_crossing = Mock()
    clock = 0.
    samples = iter([(*stopped, True)] * 5 + [(*retreat, True)] * 2 + [(*inside, True)] * 2)

    async def read(game, **kwargs):
        nonlocal clock
        clock += .36
        return next(samples)

    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=south_gate.time.time_ns))
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "read_vehicle_pose", read)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    phases = Mock()
    phases.attach_mock(ctl.key_down, "down")
    phases.attach_mock(ctl.key_up, "up")
    phases.attach_mock(brake, "brake")
    phases.attach_mock(on_crossing, "crossed")

    point, heading, crossing, alignment = await south_gate._align_and_cross(
        game, initial_pose=launch, on_crossing=on_crossing,
    )

    assert (point, heading) == inside and crossing["to"] == inside[0]
    assert alignment[0]["from"] == stopped[0] and alignment[0]["to"] == retreat[0]
    assert ctl.key_downs.count("s") == ctl.key_ups.count("s") == 1
    assert phases.mock_calls[:3] == [call.down("w"), call.up("w"), call.brake(game, "Space")]
    assert phases.mock_calls[-4:] == [call.down("w"), call.up("w"), call.brake(game, "Space"), call.crossed(crossing)]
    locate.assert_not_awaited()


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
@pytest.mark.parametrize("stopped", [(.616, 1.001), (.521, routes.GATE[1] - .006)])
async def test_south_gate_releases_throttle_and_reports_unconfirmed_crossing(monkeypatch, stopped):
    game = _make_fake_game()
    launch = ((.521, routes.GATE[1] + .054), 0.)
    locate = AsyncMock()
    monkeypatch.setattr(south_gate, "_gate_map_fix", locate)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(side_effect=[((.521, .961), 0., True), (stopped, 0., True)]))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    crossing = Mock()
    with pytest.raises(TaskError, match="未确认整车通过南门") as error:
        await south_gate._align_and_cross(game, initial_pose=launch, on_crossing=crossing, retries=0)

    assert error.value.code == "overworld_v2_gate_crossing_unconfirmed"
    assert error.value.details["position"] == list(stopped)
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    game.browser.input.hold.assert_not_awaited()
    game.browser.input.release.assert_awaited()
    crossing.assert_not_called()
    locate.assert_not_awaited()


@pytest.mark.asyncio
async def test_diagnostics_rejects_old_checkpoint_before_reading_position(monkeypatch):
    game = _make_fake_game()
    locate = AsyncMock()
    monkeypatch.setattr(workflow, "vehicle_map_fix", locate)
    with pytest.raises(ValueError, match="路线预览"):
        await workflow.survey(game, {"stage": "driving", "execute": True, "start": "patrol_checkpoint",
                                     "leg_index": 8, "waypoint_index": 2, "back_out": True})
    locate.assert_not_awaited()


def test_journal_restarts_only_legacy_unfinished_routes():
    game = _make_fake_game()
    config = SimpleNamespace(timezone="Asia/Shanghai", refresh_hour=5)
    journal = workflow.OverworldV2Journal(game, config)
    complete = {"finished": "route", "visited_legs": ["旧线"]}
    journal.daily["rounds"] = [complete]
    assert journal.current_round(1) is None
    assert workflow.report(journal, workflow.OverworldV2Defaults(), "already_done")["completed_legs"] == 0
    journal.daily["rounds"] = [complete, {"finished": False, "stage": "driving", "position": [0., 0.],
                                           "visited_legs": ["旧线"], "stuck_recoveries": 3}]
    reopened = journal.current_round(2)
    assert reopened == {"finished": False, "stage": "init", "visited_legs": [], "stuck_recoveries": 0,
                        "route_revision": routes.ROUTE_REVISION}
    assert journal.daily["rounds"][0] == complete


@pytest.mark.asyncio
async def test_gate_parks_to_relocalize_when_marker_masks_nearby_position(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    start = (routes.GATE[0] + .028, routes.GATE[1] + .145)
    estimated_position = (routes.GATE[0] + .028, routes.GATE[1] + .078)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")

    async def estimated_pose(game, previous):
        game.gate_pose_estimated = True
        return estimated_position, 342., True

    crossing = {"position_source": "minimap", "to": routes.INNER_FORK}
    alignment = AsyncMock(return_value=(routes.INNER_FORK, 0., crossing, []))
    locate = AsyncMock(return_value=(estimated_position, 342.))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", locate)
    monkeypatch.setattr(south_gate, "_anchor_gate_pose", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", estimated_pose)
    monkeypatch.setattr(south_gate, "_align_and_cross", alignment)
    monkeypatch.setattr(south_gate, "_stop_for_parking", AsyncMock())
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))

    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]
    alignment.assert_awaited_once_with(game, initial_pose=(estimated_position, 342.), blocked=False, on_crossing=None)
    locate.assert_awaited_once_with(game)
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]


@pytest.mark.asyncio
@pytest.mark.parametrize("minimap_reads_full", [False, True])
async def test_gate_road_approach_recovers_partial_unplanned_entry_before_parking(monkeypatch, minimap_reads_full):
    game = _make_fake_game()
    monkeypatch.setattr(south_gate, "_gate_location_confirmed", lambda *_: True)
    x = workflow.parking.TARGET[0]
    y = routes.GATE[1]
    approach = (south_gate.SOUTH_GATE_ROAD_CENTER[0], y + .138)
    partial = ((x, y - .006), 0.)
    retreat = ((x, y + .039), 0.)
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
    samples = [(*partial, True)] * int(minimap_reads_full) + [(*retreat, True)] * 2 + [(*inside, True)] * 2
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(side_effect=samples))
    monkeypatch.setattr(south_gate, "_stop_for_parking", stop)
    monkeypatch.setattr(south_gate, "align_parking", AsyncMock(return_value=(workflow.parking.TARGET, 0., [])))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["crossing"]["to"] == inside[0] and result["stopped"]
    assert result["alignment"][0]["from"] == partial[0]
    assert result["alignment"][0]["to"] == retreat[0]
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w", "s", "w"]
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



def test_access_road_rejoins_pavement_from_the_roadside_tents():
    position = (.20536615, 1.50164187)
    target = departure.access_road_target(position)
    assert target[0] > position[0] and target[1] > position[1]
    assert 90 < routes.bearing_deg(position, target) < 135


async def test_gate_map_budget_blocks_unplanned_open_and_failure_capture(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)

    @vehicle_control.limit_gate_map_reads
    async def drive(game):
        game.gate_map_reads.update(entry=1, final=1)
        game.gate_map_phase = "final"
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


@pytest.mark.parametrize(("reads", "phase", "allowed"), [
    ({"road": 1, "entry": 1}, "recovery", True),
    ({"entry": 1, "recovery": 1}, "recovery", False),
    ({"entry": 1, "recovery": 1}, "final", True),
    ({"entry": 1}, "final_verify", False),
    ({"final": 1}, "recovery", False),
    ({"final": 1}, "final_verify", True),
    ({"final": 1, "final_verify": 1}, "final_verify", False),
])
async def test_gate_location_recovery_and_parking_verification_have_separate_limits(reads, phase, allowed):
    game = _make_fake_game()
    game.gate_map_reads = reads.copy()
    game.gate_map_phase = phase
    game.press.side_effect = RuntimeError("opening map")
    if allowed:
        with pytest.raises(RuntimeError, match="opening map"):
            await vehicle_control.vehicle_map_fix(game)
        assert game.gate_map_reads == {**reads, phase: 1}
    else:
        with pytest.raises(TaskError) as error:
            await vehicle_control.vehicle_map_fix(game)
        assert error.value.code == "overworld_v2_gate_map_limit"
        game.press.assert_not_awaited()


async def test_gate_precision_ten_independent_rounds(monkeypatch):
    game = _make_fake_game()
    results = [dict(attempt=i, report=f"round-{i}.json", boarded=True, gate_measurement={
        "position": [i * .001, .959], "position_error": i * .001,
        "heading_error": i * .5, "passed": i <= 8,
    }) for i in range(1, 11)]
    attempt = AsyncMock(side_effect=results)
    monkeypatch.setattr(workflow, "acceptance_round", attempt)
    cmd = dict(stage="accept_boarding", execute=True, rounds=10, gate_only=True, measure_gate=True)
    report = await workflow.survey(game, cmd)
    assert attempt.await_count == 10
    assert report["gate_precision"] == pytest.approx(dict(requested=10, measured=10, passed=8,
        max_position_error=.010, max_heading_error=5., max_pair_distance=.009))
    with pytest.raises(ValueError):
        await workflow.survey(game, {**cmd, "hold_at_gate": True})
    attempt.reset_mock(side_effect=True)
    attempt.side_effect = results[:5]
    handoff = await workflow.survey(game, {**cmd, "rounds": 5, "hold_last_at_gate": True})
    assert handoff["gate_precision"]["passed"] == 5
    assert [call.args[1]["hold_at_gate"] for call in attempt.await_args_list] == [False] * 4 + [True]

async def test_visible_cruiser_after_scan_continues_without_background_motion(monkeypatch):
    game = _make_fake_game()
    monkeypatch.setattr(workflow, "_turn_camera_deg", AsyncMock())
    monkeypatch.setattr(workflow, "scenery_shift", lambda *_: -.0039)
    monkeypatch.setattr(workflow, "find_cruiser", lambda _: SimpleNamespace(center=(.3711,.5745)))
    assert await workflow._scan_road_sector(game, _blank_frame(), -1) is game.frame.return_value
    assert game.police_walk_after_scan
    game.browser.input.release.assert_not_awaited()
