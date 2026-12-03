import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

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


def test_upper_hill_turns_north_before_the_tree_seen_in_round_16():
    from cloud_nte.game.modules.overworld_v2 import doorstep

    _, aim, speed = doorstep._course("上坡", (.439, 1.132), 72.)
    assert aim < 65. and speed == 43.
    _, _, lower_speed = doorstep._course("上坡", (.352, 1.183), 65.)
    assert lower_speed == 54.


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
