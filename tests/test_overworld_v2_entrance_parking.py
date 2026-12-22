import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from cloud_nte.game.modules.overworld_v2 import parking


@pytest.mark.parametrize(("point", "heading", "steer"), [
    ((.27554, 1.58059), 272.54, "a"),  # Round 2 hit the right guardrail on this bearing.
    ((.28000, 1.60200), 245.73, "d"),
    ((.27300, 1.60300), 250.80, None),
])
async def test_west_launch_steers_from_actual_pose_to_the_road_turn(monkeypatch, point, heading, steer):
    from cloud_nte.game.modules.overworld_v2 import doorstep

    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    pulse = AsyncMock()
    monkeypatch.setattr(doorstep, "pulse_throttle", pulse)
    launch = await doorstep.launch_toward_west(game, (point, heading))
    assert launch["point"] == point and launch["heading"] == heading
    assert pulse.await_args.kwargs["steer_key"] == steer
    assert pulse.await_args.args[1] > 0
    _, aim, _ = doorstep._course("公路直行", point, heading)
    assert aim == pytest.approx(doorstep.bearing_deg(point, doorstep.ROAD_TURN) % 360.)


def test_west_road_turn_accounts_for_frame_delay_at_cruising_speed():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    point = (.159, 1.638)
    lead = doorstep.control_lead(42., .20, .05, doorstep.MAP_UNITS_PER_KMH_SECOND)
    assert doorstep._course("公路直行", point, 243.)[0] == "公路直行"
    assert doorstep._course("公路直行", point, 243., lead) == ("帐篷西端右转", 0., 43.)


def test_fence_impact_does_not_pause_throttle_before_reaching_the_trees():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    assert not doorstep._past_fence("帐篷西端右转", (.108, 1.645), 324.)
    assert not doorstep._past_fence("帐篷西侧向北", (.100, 1.630), 0.)
    assert not doorstep._past_fence("帐篷西侧向北", (.118, 1.590), 4.)
    assert doorstep._past_fence("帐篷西侧向北", (.139, 1.590), 34.)
    assert doorstep._past_fence("帐篷西侧向北", (.118, 1.580), 4.)
    assert doorstep._past_fence("上坡", (.124, 1.414), 12.)


def test_northbound_fence_approach_uses_the_existing_slope_axis():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    # nas4-2f stopped here while the successful nas4-1f run was about five
    # minimap pixels farther west on the same northbound leg.
    _, blocked_aim, speed = doorstep._course("帐篷西侧向北", (.118238, 1.590596), 1.3)
    _, clear_aim, _ = doorstep._course("帐篷西侧向北", (.109, 1.589), 1.0)
    assert blocked_aim < -5.0 and speed == 32.
    assert abs(clear_aim) < 5.0


def test_northbound_lane_correction_turns_back_before_the_fence():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    centered = doorstep._northbound_aim((.102, 1.560))
    east_of_lane = doorstep._northbound_aim((.112, 1.560))
    west_of_lane = doorstep._northbound_aim((.094, 1.560))
    assert east_of_lane < centered < west_of_lane
    assert centered == pytest.approx(0., abs=2.)


def test_northbound_aim_does_not_swing_west_immediately_before_climbing():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    for y in (1.480, 1.470, 1.4661):
        assert -5. < doorstep._northbound_aim((.1057, y)) < 0.


def test_nas_slope_deviation_rejoins_ahead_on_either_side_of_the_lane():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    # Actual points on the first bend. A perpendicular correction previously
    # commanded 120.8 degrees then -59.2 as the car crossed the centreline.
    positions = [
        (.0999, 1.4565), (.0950, 1.4436), (.0967, 1.4359), (.1070, 1.4227),
        (.1134, 1.4172), (.1364, 1.4230), (.1432, 1.4282), (.1598, 1.4306),
    ]
    courses = [doorstep._course("上坡", point, 0.) for point in positions]
    aims = [aim for _, aim, _ in courses]
    assert all(0. < aim < 55. for aim in aims)
    assert all(abs(b - a) < 20. for a, b in zip(aims, aims[1:]))
    assert courses[1][2] == courses[-1][2] == 18.
    assert doorstep._slope_speed_limit("上坡", positions[0], 54., 5.) == 34.


@pytest.mark.parametrize(("stage", "point", "desired", "error", "expected"), [
    ("上坡", (.352, 1.183), 54., 8., 30.),
    ("上坡", (.439, 1.132), 43., 8., 31.),
    ("上坡", (.404, 1.179), 54., 70., 18.),
    ("门前", (.519, 1.066), 35., -52., 18.),
])
def test_gate_slope_speed_limit_precedes_steering(stage, point, desired, error, expected):
    from cloud_nte.game.modules.overworld_v2 import doorstep

    assert doorstep._slope_speed_limit(stage, point, desired, error) == expected


def test_gate_slope_turn_guard_brakes_before_large_steering_error():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    assert doorstep._slope_turn_guard("上坡", 70., 19.) is True
    assert doorstep._slope_turn_guard("上坡", -70., 18.) is False
    assert doorstep._slope_turn_guard("帐篷西侧向北", 70., 48.) is True


@pytest.mark.parametrize(("heading", "speed"), [(350., 19), (10., 35)])
async def test_slope_braking_releases_throttle_and_steering_before_space(monkeypatch, heading, speed):
    from cloud_nte.game.modules.overworld_v2 import doorstep

    # Same off-lane fix, first with excessive yaw, then over the lowered speed limit.
    ctl = AsyncMock(held={"a", "w"})
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), gate_approach_fixes=[])
    source = SimpleNamespace(set_extra_regions=lambda *a, **kw: None, close=AsyncMock())
    sample = SimpleNamespace(tile=lambda name: 0, captured_at=0.)
    monkeypatch.setattr(doorstep, "VideoTileSource", lambda *a, **kw: source)
    monkeypatch.setattr(doorstep, "time", SimpleNamespace(monotonic=lambda: 0.))
    monkeypatch.setattr(doorstep, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(doorstep, "driving_sample", AsyncMock(side_effect=[(sample, False), InterruptedError()]))
    monkeypatch.setattr(doorstep, "arrow", lambda *a, **kw: math.radians(heading))
    monkeypatch.setattr(doorstep, "cruiser_speed_band", lambda pixels: "10-19" if speed < 20 else "20+")
    monkeypatch.setattr(doorstep, "dashboard_kmh", lambda pixels, band: speed)
    monkeypatch.setattr(doorstep, "_position_fix", lambda pixels: None)
    with pytest.raises(InterruptedError):
        await doorstep._drive_slope(game, {"point": (.095, 1.4436), "heading": heading})
    assert game.gate_drive_stage == "上坡"
    assert ctl.mock_calls == [
        call.key_up("a"), call.key_up("w"), call.key_down("Space"), call.release(),
    ]
    source.close.assert_awaited_once()


def test_lower_slope_off_lane_is_classified_before_the_car_reaches_the_trees():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    assert doorstep._slope_obstacle((.3335237202804915, 1.220561891816048)) == "lower_slope_off_lane"
    assert doorstep._slope_obstacle((.333, 1.210)) is None


def test_upper_hill_turns_north_before_the_tree_seen_in_round_16():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    _, aim, speed = doorstep._course("上坡", (.439, 1.132), 72.)
    assert aim < 65. and speed == 43.
    _, _, lower_speed = doorstep._course("上坡", (.352, 1.183), 65.)
    assert lower_speed == 54.


@pytest.mark.parametrize(("start", "heading", "after", "attempt", "clear"), [
    ((.106, 1.626), 347., (.109, 1.637), True, True),
    ((.11824, 1.59059), 6., (.117, 1.602), True, True),
    ((.11824, 1.59059), 34., None, False, False),
    ((.160, 1.59059), 6., None, False, False),
    ((.106, 1.626), 347., (.116, 1.626), True, False),
    ((.106, 1.626), 280., None, False, False),
    ((.106, 1.580), 355., None, False, False),
    (None, 355., None, False, False),
])
async def test_fence_stall_backs_into_road_only_from_verified_shoulder(monkeypatch, start, heading, after, attempt, clear):
    from cloud_nte.game.modules.overworld_v2 import doorstep

    ctl = AsyncMock()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), gate_obstacle_recoveries=[],
                           ctx=SimpleNamespace(log=lambda _: None))
    poses = iter([start, after])
    # A missing icon still cannot authorize a reverse off the shoulder.
    parked_map = AsyncMock(return_value=((.106, 1.580), heading))
    monkeypatch.setattr(doorstep, "vehicle_map_fix", parked_map)
    monkeypatch.setattr(doorstep, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(doorstep, "_position_fix", lambda _: next(poses))
    monkeypatch.setattr(doorstep, "arrow", lambda *a, **kw: math.radians(heading))
    result = await doorstep._back_from_fence(game, "帐篷西侧向北")
    assert (result is not None) == clear
    if attempt:
        ctl.hold.assert_awaited_once_with("s", 1.)
        assert game.gate_obstacle_recoveries[0]["after"] == after
    else:
        ctl.hold.assert_not_awaited()
    assert parked_map.await_count == int(start is None)


async def test_fence_badge_hides_flag_on_both_stopped_views(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import doorstep

    ctl = AsyncMock()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), gate_obstacle_recoveries=[],
                           ctx=SimpleNamespace(log=lambda _: None), gate_map_phase="driving")
    poses = iter([((.120, 1.633), 343.), ((.125, 1.647), 343.)])

    async def parked_map(game):
        assert game.gate_map_phase == "road"
        return next(poses)

    monkeypatch.setattr(doorstep, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(doorstep, "_position_fix", lambda _: None)
    monkeypatch.setattr(doorstep, "arrow", lambda *a, **kw: math.radians(343.))
    monkeypatch.setattr(doorstep, "vehicle_map_fix", parked_map)
    assert await doorstep._back_from_fence(game, "帐篷西端右转") == ((.125, 1.647), 343.)
    ctl.hold.assert_awaited_once_with("s", 1.)
    assert game.gate_map_phase == "driving"


def test_gate_bend_leaves_room_on_both_sides_of_the_successful_line():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    _, inside_aim, _ = doorstep._course("门前", (.475, 1.106), 34.)
    _, outside_aim, _ = doorstep._course("门前", (.484, 1.123), 74.)
    _, straight_aim, _ = doorstep._course("门前", (.519, 1.066), 17.)
    assert 60. < inside_aim < 82.
    assert 20. < outside_aim < 44.
    assert abs(straight_aim) < 14.


async def test_upper_tree_backoff_confirms_location_and_actual_motion(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import doorstep, driving

    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), gate_obstacle_recoveries=[],
                           ctx=SimpleNamespace(log=lambda *_: None))
    maps = AsyncMock(side_effect=[((.484, 1.123), 74.), ((.461, 1.128), 48.)])
    monkeypatch.setattr(doorstep, "vehicle_map_fix", maps)
    monkeypatch.setattr(doorstep, "_brake_to_rest", AsyncMock())
    retreat = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", retreat)
    assert await doorstep._back_from_slope_tree(game) == ((.461, 1.128), 48.)
    assert maps.await_count == 2 and retreat.await_count == 1
    assert game.gate_map_phase == "driving" and game.gate_obstacle_recoveries[0]["before"] == (.484, 1.123)


def test_upper_approach_stall_is_classified_as_a_measured_slope_obstacle():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    assert doorstep._slope_obstacle((.404, 1.179)) == "upper_approach"


@pytest.mark.parametrize(("start", "cleared", "turn", "seconds"), [
    (((.50097, 1.08704), 48.5), ((.490, 1.099), 72.), 31.5, 2.),
    (((.350, 1.166), 15.), ((.345, 1.181), 38.), 80., 1.6),
])
async def test_slope_tree_reverses_toward_open_ground_from_measured_pose(monkeypatch, start, cleared, turn, seconds):
    from cloud_nte.game.modules.overworld_v2 import doorstep, driving

    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), gate_obstacle_recoveries=[],
                           ctx=SimpleNamespace(log=lambda _: None))
    monkeypatch.setattr(doorstep, "vehicle_map_fix", AsyncMock(side_effect=[start, cleared]))
    monkeypatch.setattr(doorstep, "_brake_to_rest", AsyncMock())
    retreat = AsyncMock()
    monkeypatch.setattr(driving, "recover_from_stuck", retreat)
    assert await doorstep._back_from_slope_tree(game) == cleared
    retreat.assert_awaited_once_with(game, 1, turn_error=turn, reverse_sec=seconds)


@pytest.mark.parametrize(("point", "heading", "passes"), [
    ((.52275, .99613), 357.85, True),
    ((.52469, .99226), 355.81, True),
    ((.5237, .9942), 345., True),
    ((.5237, .9942), 344.9, False),
    ((.5350, .9942), 0., False),
    ((.518, .959), 0., False),
])
def test_demo_stop_uses_its_measured_position_and_final_heading(point, heading, passes):
    assert parking.DOORSTEP.accepts(point, heading) is passes


def test_demo_stop_can_adjust_on_the_outer_side_of_the_door():
    point = (.5237, 1.017)
    assert not parking.can_align_parking(point)
    step, turn = parking.parking_move(point, 0., 900., entrance=True, parking_target=parking.DOORSTEP)
    assert turn == 0 and step == pytest.approx(1.017 - .9942)


async def test_patrol_continues_from_this_pickups_verified_doorstep_map(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import workflow

    game, launch = object(), {"point": (.27, 1.59), "heading": 259.}
    stopped = {"gate": parking.DOORSTEP.point, "heading": 357., "map_evidence": "stop-map.png"}
    approach = AsyncMock(return_value=stopped)
    continuation = AsyncMock(return_value={"gate": parking.ENTRANCE_STOP})
    monkeypatch.setattr(workflow, "drive_to_doorstep", approach)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", continuation)
    result = await workflow.drive_gate_with_recovery(game, doorstep_launch=launch, just_boarded=True, crossing_only=True)
    approach.assert_awaited_once_with(game, launch)
    continuation.assert_awaited_once_with(game, parked_entry=stopped, just_boarded=True, crossing_only=True)
    assert result["doorstep"] == stopped and result["gate"] == parking.ENTRANCE_STOP


@pytest.mark.parametrize(("point", "heading", "passes"), [
    ((.52275, .96515), 358., True),
    ((.54058, .95483), .06, False),
    ((.518, .959), 5.1, False),
    ((.518, .9679), 0., False),
])
def test_entrance_handoff_checks_position_clearance_and_final_heading(point, heading, passes):
    assert parking.entrance_parked(point, heading) is passes


def test_entrance_parking_planner_returns_to_same_point_from_right_of_lane():
    point, heading = (.54058, .95483), .06
    for _ in range(18):
        if parking.entrance_parked(point, heading):
            break
        step, turn = parking.parking_move(point, heading, 900., entrance=True)
        delta = step * turn * 900.
        mid = math.radians(heading + delta / 2)
        point = point[0] + step * math.sin(mid), point[1] - step * math.cos(mid)
        heading = (heading + delta) % 360
        assert parking.can_align_parking(point)
    assert parking.entrance_parked(point, heading)


async def test_zero_speed_map_already_in_tolerance_needs_no_adjustment():
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()))
    point = (.52275, .96515)
    result = await parking.align_parking(game, tracked_pose=(point, 358.), entrance=True)
    assert result == (point, 358., [])
    game.browser.input.hold.assert_not_awaited()

async def test_entrance_correction_brakes_and_uses_a_new_map_for_the_final_pose(monkeypatch):
    point = (parking.ENTRANCE_STOP[0], .945)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None))
    mini = (object(), 5., None)
    brake = AsyncMock()
    fresh_pose = ((.518, .958), 358.7)

    async def read_map(game):
        assert game.gate_map_phase == "alignment"
        assert brake.await_count == 1
        game.last_parked_world_map = (0., fresh_pose[0], "fresh-map-frame")
        return fresh_pose

    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(return_value=mini))
    monkeypatch.setattr(parking, "vehicle_map_fix", read_map)
    monkeypatch.setattr(parking, "_brake_to_rest", brake)
    monkeypatch.setattr(parking, "_checkpoint_motion", lambda before, after: (0., .013))
    parked, yaw, trace = await parking.align_parking(game, tracked_pose=(point, 0.), entrance=True)

    assert (parked, yaw) == fresh_pose
    assert trace[0]["gear"] == "s"
    assert game.last_parked_world_map[2] == "fresh-map-frame"
    assert game.gate_map_phase == "driving"
