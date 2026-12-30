import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.overworld_v2 import departure, south_gate, vehicle_control


def _road_frame(name):
    frame = np.zeros((1080, 1920, 3), np.uint8)
    fixture = Path(__file__).parent / "fixtures" / "overworld_v2" / f"west_launch_{name}_shoulder.jpg"
    frame[495:870, :570] = load_template(fixture)
    return frame


async def test_reverse_then_turn_toward_opening_from_measured_heading(monkeypatch):
    ctl = AsyncMock()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(log=Mock()), frame=AsyncMock())
    monkeypatch.setattr(departure, "reference", lambda f: f)
    monkeypatch.setattr(departure, "arrow", lambda *_: math.radians(319.))
    forward = AsyncMock()
    monkeypatch.setattr(departure, "pulse_throttle", forward)
    result = await departure.start_toward_camp(game, None, initial_pose=((.276, 1.581), 259.))
    ctl.key_down.assert_awaited_once_with("s")
    ctl.hold.assert_awaited_once_with("a", result["reverse_seconds"])
    ctl.key_up.assert_awaited_once_with("s")
    assert result["post_reverse_heading"] == pytest.approx(319.)
    assert forward.await_args.kwargs["steer_key"] == "d"


def test_approach_rounds_tower_to_west_tree_to_east_then_runs_north():
    from cloud_nte.game.modules.overworld_v2.routes import path_progress, segment_progress
    points = departure.APPROACH_POINTS
    assert points[-2][0] == points[-1][0]
    for stop, radius, side in departure.CLEARANCES:
        assert path_progress(stop, points)["deviation"] > radius
        for a, b in zip(points, points[1:]):
            for t in np.linspace(0, 1, 11):
                point = tuple(x + t*(y-x) for x, y in zip(a,b))
                target = departure.approach_target(point)
                assert segment_progress(stop, point, target)["deviation"] >= radius
                if abs(point[1]-stop[1]) < .01:
                    assert (point[0]-stop[0]) * side > radius


@pytest.mark.parametrize("agrees", [False, True])
async def test_turn_can_recover_round199_frozen_position_from_two_landmarks(monkeypatch, agrees):
    frame = SimpleNamespace(pixels=_road_frame("clear"))
    flag = (.28604, 1.61174)
    road = (.27554, 1.60690) if agrees else (.32, 1.61)
    monkeypatch.setattr(vehicle_control, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(vehicle_control, "vehicle_landmark_fix", lambda _: flag)
    monkeypatch.setattr(vehicle_control, "vehicle_minimap_fix", lambda *a, **kw: road)
    from cloud_nte.game.modules.overworld import overworld_patrol
    monkeypatch.setattr(overworld_patrol, "arrow", lambda *_: math.radians(132.2))
    game = SimpleNamespace(police_pickup_position=(.26, 1.60), ctx=SimpleNamespace(log=Mock()))
    pose, yaw, seated = await vehicle_control.read_vehicle_pose(
        game, frame=frame, last_position=(.24958, 1.60397), pose_change_limit=.065, road_bridge=True)
    assert seated and yaw == pytest.approx(132.2)
    assert pose == (flag if agrees else None)


async def test_direct_launch_rechecks_a_frozen_position_before_opening_a_map(monkeypatch):
    point = (.265, 1.606)
    game = SimpleNamespace(police_pickup_position=(.26, 1.60), gate_map_phase="driving", browser=SimpleNamespace(input=AsyncMock()))
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(return_value=(point, 161., True)))
    monkeypatch.setattr(south_gate, "_road_fix_frozen", lambda *_: True)
    brake, world_map = AsyncMock(), AsyncMock()
    monkeypatch.setattr(south_gate, "_brake_to_rest", brake)
    monkeypatch.setattr(south_gate, "_gate_map_fix", world_map)
    recovered = ((.2860, 1.6117), 132.2)
    monkeypatch.setattr(south_gate, "_recover_stopped_road_pose", AsyncMock(return_value=recovered))
    assert await south_gate._gate_road_pose(game, point) == (*recovered, True)
    brake.assert_awaited_once()
    world_map.assert_not_awaited()


async def test_second_map_on_south_shoulder_still_uses_road_landmarks(monkeypatch):
    point = (.3475, 1.783)
    game = SimpleNamespace(gate_map_reads={"road": 1}, gate_map_phase="driving", ctx=SimpleNamespace(log=Mock()),
                           browser=SimpleNamespace(input=AsyncMock()))
    monkeypatch.setattr(south_gate, "_read_gate_pose", AsyncMock(return_value=(None, 119., True)))
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(south_gate, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(south_gate, "_recover_stopped_road_pose", AsyncMock(return_value=(None, None)))
    world_map = AsyncMock(return_value=(point, 119.))
    monkeypatch.setattr(south_gate, "_gate_map_fix", world_map)
    assert await south_gate._gate_road_pose(game, point) == (point, 119., True)
    world_map.assert_awaited_once_with(game, phase="road")


async def test_tree_recovery_rechecks_driver_help_after_a_missing_speedometer(monkeypatch):
    ctl = AsyncMock()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(log=Mock()))
    read = AsyncMock(side_effect=[(None, None, False), ((.48, 1.20), 0., True)])
    monkeypatch.setattr(south_gate, "_read_gate_pose", read)
    result = await south_gate._drive_past_road_obstacle(game, (.48, 1.26), (.48, 1.23), 0., "a", .3)
    assert result == (.48, 1.20)
    assert read.await_args.kwargs["use_drive_help"]
    assert [c[0] for c in ctl.method_calls] == ["key_down", "hold", "key_up", "key_down", "key_up"]
