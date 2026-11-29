from __future__ import annotations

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
    assert len(main_legs) == 14
    assert main_legs[0].from_name == "南门"
    assert main_legs[0].start == routes.GATE
    assert main_legs[-1].to_name == "中央内院"
    assert main_legs[0].points[1] == routes.atlas(351, 619)  # First fork inside the gate.
    north_return = main_legs[4].points
    assert north_return.index(routes.atlas(127, 294)) < north_return.index(routes.atlas(352, 187))
    assert main_legs[8].points[1][0] < main_legs[8].start[0]  # Westbound across the SE bridge.

    water_legs = [leg for leg in main_legs if leg.terrain == "water_crossing"]
    assert [(leg.from_name, leg.to_name) for leg in water_legs] == [("北侧过河口", "东北岸")]

    courtyard_legs = [leg for leg in main_legs if leg.terrain == "courtyard"]
    assert [leg.to_name for leg in courtyard_legs] == [
        "中央东南排",
        "中央东北角",
        "中央西北角",
        "中央西排",
        "中央内院",
    ]

    ext_legs = routes.build_route(include_northwest=True)
    assert len(ext_legs) == 16
    assert [leg.to_name for leg in ext_legs[-2:]] == ["中央内街北口", "西北内侧末点"]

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
    all_legs = routes.build_route()
    water_leg = all_legs[5]
    assert water_leg.terrain == "water_crossing"

    # Simulate starting at water_leg.start, advancing through midpoints, then arriving at each bend.
    positions = []
    for a, b in zip(water_leg.points, water_leg.points[1:]):
        positions.append(a)
        positions.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
        positions.append(b)
    idx = 0

    async def fake_pose(_game, *, last_position=None):
        nonlocal idx
        pos = positions[min(idx, len(positions) - 1)]
        idx += 1
        return pos, 90.0, True

    result = await driving.cruise_leg(game, water_leg, pose_reader=fake_pose)
    assert result.completed
    assert result.terrain == "water_crossing"
    assert result.pulses >= len(water_leg.points) - 1
    assert "w" in game.browser.input.key_downs
    assert "w" in game.browser.input.key_ups
    # Verify duty-cycle sleep durations match water_crossing speed_profile (throttle + coast).
    sleep_durations = [c.args[0] for c in sleep_mock.await_args_list]
    assert routes.PATROL_GAS_TAP in sleep_durations
    assert water_leg.speed_profile.cruise_throttle_sec not in sleep_durations
    assert water_leg.speed_profile.cruise_coast_sec in sleep_durations
    # Water crossing drives straight without side swerve keys `a` or `d`.
    assert all(k not in {"a", "d"} for k, _ in game.browser.input.held_log)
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
    assert [k for k, _ in game.browser.input.held_log].count("w") == 2
    assert "a" not in game.browser.input.key_downs


@pytest.mark.asyncio
async def test_patrol_start_calibrates_the_minimap_against_stopped_map_pose(monkeypatch):
    game = _make_fake_game()
    game.patrol_landmark_offset = ("old_landmark", (.1, .1))
    expected = (.475, .916)
    uncalibrated = (.472, .901)
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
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
    game = _make_fake_game()
    game.patrol_landmark_offset = ("gate", (.002, .013))
    expected = (.259, .780)
    raw = ("southwest", (.259, .765))
    readings = iter((None, raw, raw))
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _, **_opts: next(readings))
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: None)
    monkeypatch.setattr(vehicle_control, "_brake_to_rest", AsyncMock())
    world_map = AsyncMock(return_value=(expected, 162.))
    monkeypatch.setattr(vehicle_control, "vehicle_map_fix", world_map)

    await vehicle_control.read_vehicle_pose(game, last_position=(.245, .772), map_fallback=True, patrol=True)
    position, _, seated = await vehicle_control.read_vehicle_pose(game, last_position=expected, patrol=True)

    assert seated and position == pytest.approx(expected)
    assert game.patrol_landmark_offset[0] == "southwest"
    world_map.assert_awaited_once_with(game)


@pytest.mark.asyncio
async def test_open_patrol_road_keeps_using_good_minimap_motion_past_narrow_limit(monkeypatch):
    game = _make_fake_game()
    game.patrol_odometry_distance = .24
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: None)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *_: None)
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
    assert ("a", .44) in game.browser.input.held_log
    assert game.browser.input.key_downs.count("w") == game.browser.input.key_ups.count("w") == 1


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
    leg = replace(original, points=(south_gate.FORK_APPROACH, *original.points[2:7]))
    approaching = (.437, .875)
    on_outgoing_lane = (.419, .809)
    poses = AsyncMock(side_effect=[
        (approaching, 318., True), (on_outgoing_lane, 34., True),
        (on_outgoing_lane, 34., True), (on_outgoing_lane, 34., True),
        (leg.end, 317., True),
    ])

    result = await driving.cruise_leg(game, leg, pose_reader=poses, first_waypoint=3, start_position=approaching)

    assert result.completed and result.pulses == 2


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
async def test_round102_southwest_slope_turns_before_the_corner_and_gets_initial_traction(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[11:14])
    approaching = (.246, .827)
    poses = AsyncMock(side_effect=[(approaching, 190., True), (leg.points[1], 220., True), (leg.end, 242., True)])
    throttle = AsyncMock()
    monkeypatch.setattr(driving, "pulse_throttle", throttle)

    result = await driving.cruise_leg(game, leg, pose_reader=poses, start_position=approaching)

    assert result.completed and result.pulses == 1
    assert throttle.await_args.args[1] == .42
    assert throttle.await_args.kwargs["steer_key"] == "d"


@pytest.mark.asyncio
async def test_round103_barracks_does_not_replay_the_right_turn_from_a_different_heading(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "zero"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[13:15])
    approaching = (.222, .855)
    poses = AsyncMock(side_effect=[(approaching, 220., True), (leg.end, 290., True)])
    throttle = AsyncMock()
    monkeypatch.setattr(driving, "pulse_throttle", throttle)

    await driving.cruise_leg(game, leg, pose_reader=poses, start_position=approaching)

    assert throttle.await_args.args[1] == .42
    assert throttle.await_args.kwargs["steer_key"] == "d"
    assert not game.browser.input.held_log


@pytest.mark.asyncio
async def test_round104_early_southwest_bend_keeps_traction_while_steering_toward_the_road(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[6:9])
    approaching = (.376, .757)
    poses = AsyncMock(side_effect=[(approaching, 334., True), (leg.points[1], 286., True), (leg.end, 300., True)])
    throttle = AsyncMock()
    monkeypatch.setattr(driving, "pulse_throttle", throttle)
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())

    await driving.cruise_leg(game, leg, pose_reader=poses, start_position=approaching)

    throttle.assert_awaited_once_with(game, .14, 0)
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["a"]
    assert driving.asyncio.sleep.await_args_list[0].args[0] > .40


@pytest.mark.asyncio
async def test_round105_southwest_bend_reverses_when_off_road_and_facing_away(monkeypatch):
    from dataclasses import replace

    game = _make_fake_game()
    game.gate_speed_band = "1-9"
    original = routes.build_route()[0]
    leg = replace(original, points=original.points[6:9])
    off_road = (.337, .718)
    poses = AsyncMock(side_effect=[(off_road, 322., True), (leg.points[1], 273., True), (leg.end, 300., True)])
    reverse = AsyncMock()
    throttle = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", reverse)
    monkeypatch.setattr(driving, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(driving, "pulse_throttle", throttle)

    result = await driving.cruise_leg(game, leg, pose_reader=poses, start_position=off_road)

    assert result.completed and result.stuck_recoveries == 1
    assert reverse.await_args.kwargs["turn_error"] < -85
    assert reverse.await_args.kwargs["reverse_sec"] == .85
    throttle.assert_not_awaited()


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
    driving.asyncio.sleep.assert_awaited_once_with(.22)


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

    presses = [call("m", settle=.5)]
    if first_m_missed:
        presses.append(call("m", settle=.65))
    assert game.press.await_args_list == [*presses, call("Escape", settle=.40)]
    game.wait_text.assert_not_awaited()
    game.tap.assert_awaited_once_with(.05, .369, settle=.35)


@pytest.mark.asyncio
async def test_patrol_keeps_rolling_through_ordinary_photo_handoffs(monkeypatch):
    game = _make_fake_game()
    itinerary = routes.build_route()
    cruise = AsyncMock(side_effect=[
        driving.CruiseResult(leg.index, leg.from_name, leg.to_name, leg.terrain, leg.end, 0, 0, True)
        for leg in itinerary
    ])
    brake = AsyncMock()
    photos = AsyncMock()
    monkeypatch.setattr(driving, "cruise_leg", cruise)
    monkeypatch.setattr(driving, "_brake_to_rest", brake)

    await driving.cruise_route(game, itinerary, on_leg_done=photos)

    assert [leg.index for leg, call in zip(itinerary, cruise.await_args_list) if call.kwargs["stop_at_end"]] == [9, 13, 14]
    assert brake.await_count == 2
    assert photos.await_count == len(itinerary)


@pytest.mark.asyncio
async def test_patrol_reuses_a_planned_stop_to_reanchor_the_next_leg(monkeypatch):
    game = _make_fake_game()
    game.patrol_odometry_distance = .26
    itinerary = routes.build_route()[8:10]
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


def test_signpost_pose_rejoins_current_lane_before_its_next_bend():
    start, end = routes.build_route()[0].points[2:4]
    for offset in (-.014, .014):
        car = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2 + offset)
        aim = driving.lane_aim(car, start, end, entry_turn=True)
        projected = routes.segment_progress(car, start, end)
        correction = routes.segment_progress(aim, start, end)
        assert correction["deviation"] < 1e-8
        assert projected["t_raw"] < correction["t_raw"] < 1.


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
    launch = (.4366011617, 1.7040851888)
    assert south_gate._pylon_bypass((.38, 1.65)) is None
    assert south_gate._pylon_bypass((.49, 1.39)) is None
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (launch, 3.1))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=[
        ((.397, 1.398), 355., True), (routes.INNER_FORK, 0., True),
    ]))
    monkeypatch.setattr(south_gate, "_park_at_fork", AsyncMock(return_value=(routes.INNER_FORK, 0., "fork.png")))

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["fixes"][0]["target"] == south_gate.WEST_OF_PYLON
    assert result["fixes"][0]["steer"] == "a"
    assert result["fixes"][1]["target"] == routes.GATE


def test_northeast_bridge_approach_steers_back_into_forward_lane():
    start, corner, approach = routes.build_route()[6].points[:3]
    car = (.854, .264)
    aim = driving.lane_aim(car, start, corner, outgoing=approach, heading=162.)

    assert routes.segment_progress(aim, corner, approach)["deviation"] < .001
    assert aim[1] > car[1]


def test_southeast_bridge_turn_starts_before_the_edge_of_the_road():
    road = routes.build_route()[7]
    start, bend, mouth = road.points[1:4]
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
async def test_patrol_does_not_turn_back_after_three_short_bends(monkeypatch):
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    game = _make_fake_game()
    leg = routes.build_route()[4]
    after_gap = ((.136, .456), 201., True)
    points = leg.points[24:29]
    section = routes.RouteLeg(leg.index, leg.from_name, leg.to_name, leg.terrain, points, leg.speed_profile)
    poses = AsyncMock(side_effect=[after_gap, after_gap, after_gap, (points[-1], 201., True)])

    result = await driving.cruise_leg(game, section, pose_reader=poses)

    assert result.completed and result.pulses == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("position", "heading"), [((.154684, .835462), 286.), ((.153, .826), 284.)])
async def test_southwest_patrol_follows_the_outgoing_lane_without_turning_back_to_a_vertex(position, heading):
    from dataclasses import replace

    game = _make_fake_game()
    leg = routes.build_route()[0]
    leg = replace(leg, points=leg.points[:18])
    poses = AsyncMock(side_effect=[(position, heading, True), (leg.points[16], 297., True), (leg.end, 347., True)])

    result = await driving.cruise_leg(game, leg, first_waypoint=15, start_position=position, pose_reader=poses)

    assert result.completed and result.pulses == 0
    assert not game.browser.input.held_log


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
    assert wait_with_limit.await_args_list[-2:] == [call(game, reverse_sec - reverse_sec * .4),
                                                   call(game, reverse_sec * .4)]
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
async def test_gate_relocates_when_still_driving_without_minimap_position(monkeypatch):
    game = _make_fake_game()
    minimap = object()
    game.gate_previous_mini = object()
    monkeypatch.setattr(south_gate, "read_vehicle_pose", AsyncMock(return_value=(None, 200., True)))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=((.7, 1.37), 204.)))
    monkeypatch.setattr(south_gate, "launch_reference", lambda pixels, pose: (pose, minimap, 4.))
    assert await south_gate._gate_road_pose(game, (.76, 1.37)) == ((.7, 1.37), 204., True)
    assert game.gate_pose_relocated and "w" in game.browser.input.key_ups
    assert game.gate_previous_mini is minimap and game.gate_heading_bias == 4.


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
async def test_gate_trims_heading_when_the_position_is_temporarily_estimated(monkeypatch):
    game = _make_fake_game()
    start = (.532, routes.GATE[1] + .071)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 2.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "1-9")
    samples = iter(((start, 2., True), (routes.INNER_FORK, 350., False)))

    async def move(game, previous):
        point, heading, game.gate_pose_estimated = next(samples)
        return point, heading, True

    monkeypatch.setattr(south_gate, "_gate_road_pose", move)
    monkeypatch.setattr(south_gate, "_park_at_fork", AsyncMock(return_value=(routes.INNER_FORK, 350., "fork.png")))

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["stopped"] and result["fixes"][1]["steer"] == "a"
    assert ("a", .12) in game.browser.input.held_log


@pytest.mark.asyncio
async def test_gate_reverses_after_repeated_zero_speed_even_with_a_masked_marker(monkeypatch):
    game = _make_fake_game()
    start = (.533, 1.020)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 357.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "pulse_throttle", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_map_fix", AsyncMock(return_value=(start, 357.)))
    monkeypatch.setattr(south_gate, "_park_at_fork", AsyncMock(return_value=(south_gate.FORK_APPROACH, 354., "fork.png")))
    centered = (south_gate.SOUTH_GATE_ROAD_CENTER[0], routes.GATE[1] + .060)
    reversed_frames = iter((centered, centered, south_gate.FORK_APPROACH))

    async def move(game, previous):
        if any(key == "s" for key, _ in game.browser.input.held_log):
            return next(reversed_frames), 0., True
        game.gate_pose_estimated = True
        return previous, 357., True

    monkeypatch.setattr(south_gate, "_gate_road_pose", move)

    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]
    assert [key for key, _ in game.browser.input.held_log].count("s") == 1
    assert "a" in game.browser.input.key_downs
    assert south_gate.pulse_throttle.await_count == 5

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
@pytest.mark.parametrize(("heading", "steer"), [(255, "d"), (90, "a")])
async def test_camp_launch_accelerates_and_turns_toward_first_road_point(monkeypatch, heading, steer):
    game = _make_fake_game()
    point = (.267, 1.587)
    monkeypatch.setattr(departure, "_roadside_pose", lambda pixels: (point, heading))
    monkeypatch.setattr(departure.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(departure, "cruiser_speed_band", lambda _: "zero")
    telemetry = await departure.start_toward_camp(game, _blank_frame())
    assert telemetry["target"] == routes.GATE
    assert game.browser.input.key_downs == game.browser.input.key_ups == ["w"]
    assert game.browser.input.held_log == [(steer, .65)]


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
    assert result.details["total_legs"] == 14
    assert game.ctx.persisted  # persisted to overworld_v2 period
    kind, key, _ = game.ctx.persisted[-1]
    assert kind == "overworld_v2"
    assert key.startswith("v2:")

    # Survey plan & sample stage
    plan = await overworld_v2.survey(None, {"stage": "plan", "include_northwest": True})
    assert plan["total_legs"] == 16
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
@pytest.mark.parametrize("mode", ["rolling", "reverse"])
async def test_last_door_attempt_starts_throttle_after_meter_before_evidence(monkeypatch, mode):
    game = _make_fake_game()
    game.texts.side_effect = AssertionError("高亮驾驶行和驾驶仪表已经可用")
    monkeypatch.setattr(workflow, "selected_drive_row", lambda _: True)
    monkeypatch.setattr(workflow, "police_driver_meter", lambda _: events.append("meter") or True)
    monkeypatch.setattr(workflow, "bike_offset", lambda _: None)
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
    game.capture_evidence.side_effect = capture
    async def first_turn(game, pixels, *, initial_pose=None):
        assert initial_pose == ((.3817, 1.6596), 14.)
        game.police_first_gas_at = workflow.time.monotonic()
        events.append("camp_turn")
        return {"turn": 45}

    monkeypatch.setattr(workflow, "start_toward_camp", first_turn)
    monkeypatch.setattr(workflow, "boarding_departure", lambda _: mode)
    async def reverse(*args, **kwargs):
        events.append("reverse_stop")
        return _blank_frame(), {}
    async def map_fix(game):
        events.append("world_map")
        return (.3817, 1.6596), 14.
    monkeypatch.setattr(workflow, "reverse_and_stop", reverse)
    monkeypatch.setattr(workflow, "vehicle_map_fix", map_fix)
    result = await workflow._approach_police_car(game, attempts=range(1, 2), to_camp=True)
    assert events == ["F", "meter", *(["reverse_stop"] if mode == "reverse" else []),
                      "world_map", "camp_turn", "capture", "capture", "capture"]
    game.press.assert_awaited_once_with("f", settle=0)
    assert result["f_to_throttle"] >= 0 and result["police_lock"] and result["camp_departure"]["turn"] == 45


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

@pytest.mark.asyncio
async def test_gate_drive_aligns_before_cruise_then_coasts_into_gate(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    x, y = routes.GATE
    start = (.30, 1.45)
    heading = routes.bearing_deg(start, routes.GATE)
    positions = iter([(start, heading), ((x, y + .08), 22.), ((x, y), 0.), (routes.INNER_FORK, 0.)])
    async def moving_pose(game, previous):
        point, bearing = next(positions)
        if point == start:
            assert ctl.key_downs == ["w"] and not ctl.key_ups
            assert ctl.held_log == [("d", .65)]
        elif point == (x, y + .08):
            assert ctl.key_downs.count("w") == ctl.key_ups.count("w") + 1
        elif point == (x, y):
            # At zero speed keep power on the slope while steering back onto the road.
            assert ctl.key_downs.count("w") == ctl.key_ups.count("w") + 1
            assert ctl.held_log[-1][0] == "a"
        else:
            assert ctl.key_downs.count("w") == ctl.key_ups.count("w") + 1
        assert all(key != "Space" for key, _ in ctl.held_log)
        return point, bearing, True

    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, heading - 60))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "_gate_road_pose", moving_pose)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert result["stopped"] and result["alignment_seconds"] is not None
    assert ctl.held_log[-2:] == [("Space", .38)] * 2


def test_gate_line_crossed_between_round_57_fixes():
    assert south_gate._crossed_south_gate((.531946, .987629), (.463698, .854792))
    assert not south_gate._crossed_south_gate((.531946, 1.02), (.530685, .994846))
    assert not south_gate._crossed_south_gate((.30, 1.01), (.30, .93))
    x, y = routes.GATE
    assert not south_gate._crossed_south_gate((x, y + .02), (x, y))
    assert south_gate._crossed_south_gate((x, y), (x, y - .01))


@pytest.mark.asyncio
async def test_gate_relocation_into_camp_switches_to_fork_without_claiming_crossing(monkeypatch):
    game = _make_fake_game()
    x, y = routes.GATE
    approach = (x, y + .065)
    inside = (x, y - .018)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (approach, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)

    async def sample(game, previous):
        if previous == approach:
            await game.browser.input.key_up("w")
            game.gate_speed_band = "10-19"
            game.gate_pose_relocated = True
            return inside, 0., True
        assert previous == inside and game.browser.input.key_downs == ["w"]
        return routes.INNER_FORK, 0., True

    monkeypatch.setattr(south_gate, "_gate_road_pose", sample)
    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["stopped"] and result["crossing"] is None


@pytest.mark.asyncio
async def test_gate_wall_recovery_does_not_count_map_jitter_as_reverse_progress(monkeypatch):
    game = _make_fake_game()
    x, y = routes.GATE
    outside = (x - .104, y + .005)
    apparent_shift = (outside[0], y - .011)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (outside, 110.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    read_pose = AsyncMock(return_value=(apparent_shift, 110., True))
    world_map = AsyncMock(return_value=(outside, 110.))
    monkeypatch.setattr(south_gate, "_gate_road_pose", read_pose)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", world_map)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())

    with pytest.raises(TaskError) as error:
        await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert error.value.code == "overworld_v2_wall_clearance"
    assert read_pose.await_count == 8
    assert world_map.await_args_list == [call(game), call(game)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("wall_side", "reverse_steer"), [(-1, "d"), (1, "a")])
async def test_wall_retreat_steers_the_rear_towards_opening(monkeypatch, wall_side, reverse_steer):
    game = _make_fake_game()
    x, y = routes.GATE
    start = (x + wall_side * .03, y + .033)
    stale_minimap = (x - wall_side * .03, y + .033)
    clearance = (x + wall_side * .025, y + .058)
    heading = (-wall_side * 18.) % 360
    poses = AsyncMock(side_effect=[(clearance, heading, True), (clearance, heading, True),
                                   (routes.INNER_FORK, 0., True)])
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (stale_minimap, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)
    monkeypatch.setattr(south_gate, "_gate_road_pose", poses)
    brake = AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    world_map = AsyncMock(return_value=(start, 0.))
    monkeypatch.setattr(south_gate, "_gate_map_fix", world_map)

    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert result["stopped"] and result["crossing"]["from"] == clearance
    assert game.browser.input.key_downs[0] == reverse_steer
    assert [key for key, _ in game.browser.input.held_log].count("s") == 1
    assert brake.await_args_list == [call(game, "Space"), call(game, "Space")]
    world_map.assert_awaited_once_with(game)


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


@pytest.mark.asyncio
async def test_round64_small_error_corrects_while_holding_throttle(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    start = (.38169565217391305, 1.6595652173913045)
    assert abs(departure._gate_intercept(start, 14.)) > departure.GATE_HALF_WIDTH
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 14.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)

    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")

    async def follow(game, previous):
        if previous[1] < routes.GATE[1]:
            return routes.INNER_FORK, 0., True
        assert ctl.key_downs == ["w"] and not ctl.key_ups
        if previous == start:
            assert not ctl.held_log  # Two degrees is inside the straight-ahead tolerance.
            # Round 67: the apparent miss grew while the wheels were rolling.
            return (.3991, 1.6161), 24., True
        if previous == (.3991, 1.6161):
            assert ctl.held_log[-1][0] == "a"
            return (.3991, 1.57), 24., True
        assert ctl.held_log[-1][0] == "a" and .08 <= ctl.held_log[-1][1] <= .65
        if previous == (.3991, 1.57):
            return (.40, 1.55), routes.bearing_deg((.40, 1.55), routes.GATE), True
        return (routes.GATE[0], routes.GATE[1] - .003), 0., True

    monkeypatch.setattr(south_gate, "_gate_road_pose", follow)
    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert result["crossing"] and result["stopped"]


@pytest.mark.asyncio
async def test_round69_coasts_early_then_powers_up_after_gate_turn(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    start = (.4426, 1.3988)
    turn = (.4643, 1.3379)
    aligned = (.477, 1.30)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 18.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "20+")
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)

    async def move(game, previous):
        if previous == start:
            assert not ctl.key_downs and not ctl.key_ups
            return turn, 23., True
        if previous == turn:
            assert not ctl.key_ups and ctl.held_log[-1][0] == "a"
            assert all(k != "Space" for k, _ in ctl.held_log)
            game.gate_speed_band = "10-19"
            return aligned, routes.bearing_deg(aligned, routes.GATE), True
        if previous == aligned:
            assert ctl.key_downs == ["w"] and not ctl.key_ups
            return (routes.GATE[0], routes.GATE[1] - .003), 0., True
        return routes.INNER_FORK, 0., True

    monkeypatch.setattr(south_gate, "_gate_road_pose", move)
    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("approach", ["parallel", "round76"])
async def test_fast_gate_entry_taps_brake_outside_then_brakes_inside(monkeypatch, approach):
    game = _make_fake_game()
    ctl = game.browser.input
    x, y = routes.GATE
    # A parallel line just inside the right post is enough to enter.
    start, heading = ((x + .012, y + .09), 0.) if approach == "parallel" else ((.55224, 1.02512), 337.)
    door = (x + .012, y + .016)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, heading))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "20+")
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)

    async def sample(game, previous):
        assert all(duration == .12 for key, duration in ctl.held_log if key == "Space")
        if previous == start:
            assert "w" not in ctl.key_downs
            return door, 0., True
        assert previous == door and "w" not in ctl.key_downs
        return routes.INNER_FORK, 0., True

    monkeypatch.setattr(south_gate, "_gate_road_pose", sample)
    arrival = await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert arrival["crossing"]["from"] == door and arrival["stopped"]
    assert [action for action in ctl.held_log if action[0] == "Space"] == [("Space", .12), ("Space", .38)] + [("Space", .38)] * 2


def test_fork_accepts_west_branch_without_turning_back_to_pin():
    assert south_gate._at_fork((.4647, .9390))  # Round 57 stayed here seeking the exact pin.
    assert not south_gate._at_fork(routes.GATE)
    assert not south_gate._at_fork((.61, .94))
    assert not south_gate._at_fork((.25, .79))


def test_fork_accepts_the_surveyed_inside_staging_pose_without_stopping_on_the_gate():
    assert south_gate._at_fork((.5139462348, .9607058197))  # Manual checkpoint before the west turn.
    assert south_gate._at_fork((.5231142947, .9613966088))  # First inside fix in round 96.
    assert not south_gate._at_fork((.5194, .973))
    assert not south_gate._at_fork((.537, .9607))


@pytest.mark.asyncio
async def test_gate_eases_off_before_the_door_and_powers_the_slope_if_speed_drops(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    x, y = south_gate.SOUTH_GATE_ROAD_CENTER
    start = (x, y + .090)
    samples = iter((((x, y + .060), "10-19", True), ((x, y + .025), "1-9", False),
                    (routes.INNER_FORK, "10-19", False)))
    gas = AsyncMock()

    async def sample(game, previous):
        point, speed, powered = next(samples)
        assert ctl.key_downs.count("w") - ctl.key_ups.count("w") == powered
        game.gate_speed_band = speed
        return point, 0., True

    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, 0.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "10-19")
    monkeypatch.setattr(south_gate, "_gate_road_pose", sample)
    monkeypatch.setattr(south_gate, "pulse_throttle", gas)
    monkeypatch.setattr(south_gate, "_park_at_fork", AsyncMock(return_value=(routes.INNER_FORK, 0., "fork.png")))

    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]
    gas.assert_awaited_once_with(game, .24, 0, steer_key=None, steer_seconds=0.)
    assert [(key, seconds) for key, seconds in ctl.held_log if key == "Space"] == [("Space", .38)]


@pytest.mark.asyncio
async def test_gate_overshoot_brakes_and_reverses_to_first_fork(monkeypatch):
    game = _make_fake_game()
    ctl = game.browser.input
    gate_x, gate_y = routes.GATE
    _, fork_y = routes.INNER_FORK
    beyond = (gate_x, fork_y - .065)
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: ((gate_x, gate_y + .01), 0.))
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=(beyond, 0.)))
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=[
        (beyond, 0., True), (routes.INNER_FORK, 0., True),
    ]))
    monkeypatch.setattr(south_gate, "_park_at_fork", AsyncMock(return_value=(routes.INNER_FORK, 0., "fork.png")))

    arrival = await south_gate.drive_to_camp_gate(game, just_boarded=True)

    assert arrival["stopped"] and arrival["crossing"] and arrival["gate"] == routes.INNER_FORK
    assert ctl.key_downs.count("w") == 1
    assert ("s", .58) in ctl.held_log
    south_gate._brake_to_rest.assert_awaited_once_with(game, "Space")


@pytest.mark.asyncio
async def test_fork_handoff_starts_on_left_branch(monkeypatch):
    game = _make_fake_game()
    pos = (.4647, .9390)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", AsyncMock(return_value={"gate": pos, "heading": 302.}))
    cruise = AsyncMock(return_value=[])
    monkeypatch.setattr(workflow, "cruise_route", cruise)
    monkeypatch.setattr(workflow, "_brake_to_rest", AsyncMock())
    await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults())
    legs = cruise.await_args.args[1]
    assert legs[0].start == pos and cruise.await_args.kwargs["initial_heading"] == 302.
    assert routes.GATE not in legs[0].points and routes.INNER_FORK not in legs[0].points
    assert legs[1:] == routes.build_route()[1:]
    assert legs[-1].to_name == "中央内院"


@pytest.mark.asyncio
async def test_courtyard_turn_backs_up_and_waits_for_enemy_reaction(monkeypatch):
    game = _make_fake_game()
    leg = routes.build_route()[11]
    brake = AsyncMock()
    wait = AsyncMock()
    monkeypatch.setattr(driving, "_brake_to_rest", brake)
    monkeypatch.setattr(driving, "_patrol_speed_wait", AsyncMock(return_value=True))
    monkeypatch.setattr(driving.asyncio, "sleep", wait)
    poses = AsyncMock(return_value=(leg.end, 276., True))

    await driving.cruise_leg(game, leg, first_waypoint=len(leg.points) - 1, pose_reader=poses)

    assert "s" in game.browser.input.key_downs and "s" in game.browser.input.key_ups
    driving._patrol_speed_wait.assert_awaited_once_with(game, .90)
    assert "d" in game.browser.input.key_downs and "d" in game.browser.input.key_ups
    assert brake.await_count == 2
    wait.assert_awaited_once_with(2.5)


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
async def test_northeast_bridge_exit_keeps_going_after_leaving_deck():
    from dataclasses import replace

    game = _make_fake_game()
    road = routes.build_route()[6]
    bridge = replace(road, points=road.points[:6])
    pose = AsyncMock(return_value=((.927, .450), 164., True))

    result = await driving.cruise_leg(
        game, bridge, first_waypoint=5, stop_at_end=True, outgoing_point=road.points[6], pose_reader=pose,
    )

    assert result.completed and result.pulses == 0
    assert [event["name"] for event in result.bridge_events] == ["东北斜桥驶出"]


@pytest.mark.asyncio
@pytest.mark.parametrize("index,expected", [(7, ["东北斜桥入口", "东北斜桥驶出"]),
                                            (9, ["东南桥东端入口", "东南桥西端驶出"])])
async def test_bridge_coasts_and_logs_travel_direction(monkeypatch, index, expected):
    game = _make_fake_game()
    game.gate_speed_band = "20+"
    leg = routes.build_route()[index-1]
    poses = []
    for a, b in zip(leg.points, leg.points[1:]):
        poses.extend([(a, routes.bearing_deg(a,b), True), (b, routes.bearing_deg(a,b), True)])
    monkeypatch.setattr(driving.asyncio, "sleep", AsyncMock())
    result = await driving.cruise_leg(game, leg, pose_reader=AsyncMock(side_effect=poses))
    assert [e["name"] for e in result.bridge_events] == expected
    assert "w" not in game.browser.input.key_downs
    assert ("Space", .22) in game.browser.input.held_log

@pytest.mark.asyncio
@pytest.mark.parametrize(("offset", "side"), [(-90, "a"), (90, "d"), (3, None)])
async def test_reverse_turn_and_full_stop(monkeypatch, offset, side):
    game = _make_fake_game()
    point = (.573, 1.520)
    heading = routes.bearing_deg(point, routes.GATE) + offset
    monkeypatch.setattr(departure, "_roadside_pose", lambda _: (point, heading))
    monkeypatch.setattr(vehicle_control, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(departure, "cruiser_speed_band", lambda _: "1-9")
    monkeypatch.setattr(departure.asyncio, "sleep", AsyncMock())
    _, result = await departure.reverse_and_stop(game, _blank_frame())
    assert result["reverse_steer"] == side
    ctl = game.browser.input
    assert ctl.key_downs == ctl.key_ups
    assert ctl.key_ups[-1] == "Space"
    assert all(key == side and duration <= .40 for key, duration in ctl.held_log)


@pytest.mark.asyncio
async def test_reverse_round61_stalled_meter_unknown(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import vision
    game = _make_fake_game()
    speeds = iter(["zero", "20+", "20+", "unknown", "unknown", "unknown"])
    monkeypatch.setattr(vision, "road_cross_section", lambda _: pytest.fail("倒车只使用地图车位与箭头"))
    monkeypatch.setattr(departure, "cruiser_speed_band", lambda _: next(speeds))
    monkeypatch.setattr(departure, "_roadside_pose", lambda _: ((.3643, 1.5987), 277.))
    monkeypatch.setattr(departure, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(departure.asyncio, "sleep", AsyncMock())
    _, telemetry = await departure.reverse_and_stop(game, _blank_frame())
    assert telemetry["reason"] == "倒车曾有速度，现已停住，松 S 驶离"
    ctl = game.browser.input
    assert ctl.key_downs == ctl.key_ups and ctl.key_downs.count("s") <= 2


def test_yellow_sapling_line_and_round59_wall_miss():
    # Registered from the user's successful 00:09 video frame.
    point, heading = (.573, 1.52043), 352.84
    assert abs(departure._gate_intercept(point, heading)) < departure.GATE_HALF_WIDTH
    assert departure._gate_intercept((.59358, .98759), 320) > departure.GATE_HALF_WIDTH
    assert departure.departure_mode(point, heading) == "direct"
    assert departure.departure_mode((.59358, .98759), 320) == "wall"
    assert departure.departure_mode((.45, .98759), 40) == "wall"
    assert departure.departure_mode((.5913, 1.5192), 4) == "rolling"
    assert departure.departure_mode((.3643, 1.5987), 277) == "reverse"


@pytest.mark.asyncio
@pytest.mark.parametrize("sign,side", [(1, "a"), (-1, "d")])
async def test_wall_miss_backs_out_on_either_side(monkeypatch, sign, side):
    game = _make_fake_game()
    x, y = routes.GATE
    start, outside = (x + sign * .074, y + .002), (x + sign * .045, y + .10)
    poses = iter([(outside, 0., True), (outside, 0., True), (routes.INNER_FORK, 0., True)])
    async def move(game, previous):
        if previous == start:
            assert game.browser.input.held_log == [("s", .45)]
            assert game.browser.input.key_ups == [side]
        return next(poses)
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (start, -40. * sign))
    monkeypatch.setattr(south_gate, "_gate_road_pose", move)
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_gate_map_fix", AsyncMock(return_value=(start, -40. * sign)))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)
    assert (await south_gate.drive_to_camp_gate(game, just_boarded=True))["stopped"]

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


def test_gate_reverse_straightens_after_entering_the_strip():
    origin = south_gate.SOUTH_GATE_ROAD_CENTER
    assert south_gate._doorway_backing_steer((origin[0] + .024, origin[1]), 0., True) == "a"
    assert south_gate._doorway_backing_steer((origin[0] + .010, origin[1]), 28., True) == "d"
    assert south_gate._doorway_backing_steer((origin[0] + .010, origin[1]), 0., True) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "first_side"), [(24., "d"), (-24., "a")])
async def test_gate_stall_reverses_then_steers_from_fresh_pose(monkeypatch, error, first_side):
    from itertools import count
    frames = count()
    monkeypatch.setattr(south_gate, "time", SimpleNamespace(monotonic=lambda: next(frames) * .20,
                                                            time_ns=south_gate.time.time_ns))
    game = _make_fake_game()
    ctl = game.browser.input
    point = (.5759, 1.2354)
    bearing = routes.bearing_deg(point, routes.GATE)
    pulse = AsyncMock()
    async def pose(game, previous):
        if pulse.await_count == 2:
            return routes.INNER_FORK, 0., True
        if reverse.await_count > pulse.await_count:
            return point, bearing - error, True
        return point, bearing + error, True

    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (point, bearing + error))
    monkeypatch.setattr(south_gate, "_gate_road_pose", pose)
    reverse = AsyncMock()
    monkeypatch.setattr(south_gate, "_back_away", reverse)
    monkeypatch.setattr(south_gate, "vehicle_map_fix", AsyncMock(return_value=(point, bearing - error)))
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "pulse_throttle", pulse)
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)
    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert result["stopped"]
    assert reverse.await_count == 2
    assert [call.kwargs["steer_key"] for call in pulse.await_args_list] == [
        first_side, "a" if first_side == "d" else "d"
    ]
    assert [call.kwargs["steer_seconds"] for call in pulse.await_args_list] == [.35, .58]

@pytest.mark.asyncio
async def test_gate_entry_at_rest_powers_forward_before_any_reverse(monkeypatch):
    game = _make_fake_game()
    point = (.5454869565, 1.1267043478)
    # The recorded gate-entry state is already past the approach waypoint.
    monkeypatch.setattr(south_gate, "_roadside_pose", lambda _: (point, 336.))
    monkeypatch.setattr(south_gate, "police_driver_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(south_gate, "stopped_police_meter", lambda _: True)
    monkeypatch.setattr(south_gate, "vehicle_minimap_fix", lambda *_: routes.INNER_FORK)
    monkeypatch.setattr(south_gate, "_gate_road_pose", AsyncMock(side_effect=[
        (point, 336., True), (routes.INNER_FORK, 336., True)
    ]))
    gas = AsyncMock()
    monkeypatch.setattr(south_gate, "pulse_throttle", gas)
    result = await south_gate.drive_to_camp_gate(game, just_boarded=True)
    assert result["stopped"] and gas.await_count == 0
    assert game.browser.input.key_downs.count("w") == game.browser.input.key_ups.count("w") == 1
    assert all(key != "s" for key, _ in game.browser.input.held_log)
