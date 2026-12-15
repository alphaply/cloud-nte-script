import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.party import PartyPanel
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.overworld_v2 import camp_drive, routes, workflow
from cloud_nte.game.modules.overworld_v2.parking import DOORSTEP


def test_player_circuit_keeps_west_loop_bridge_order_and_second_ramp():
    legs = routes.build_demo_route()
    assert [leg.index for leg in legs] == list(range(1, 18))
    assert legs[0].start == DOORSTEP.point
    assert all(a.end == b.start for a, b in zip(legs, legs[1:]))
    assert min(x for leg in legs[:4] for x, y in leg.points) < .07
    assert min(y for x, y in legs[3].points) < .095
    # In a live run, driving straight north at (.115, .358) hit the hillside.
    west_bend = min(legs[3].points, key=lambda p: abs(p[1] - .358))
    assert west_bend[0] < .080 and abs(west_bend[1] - .358) < .012
    markers = [routes.CAMP_BRIDGE_MARKERS[p] for leg in legs for p in leg.points[1:] if p in routes.CAMP_BRIDGE_MARKERS]
    assert markers == ["东北斜桥入口", "东北斜桥驶出", "东南桥东端入口", "东南桥西端驶出"]
    ramp = legs[-1]
    assert ramp.points[1:-1] == routes.CAMP_SOUTH_RAMP
    crest = ramp.points.index(routes.CAMP_SOUTH_RAMP_CREST)
    assert abs(routes.angle_diff_deg(routes.bearing_deg(*ramp.points[crest-1:crest+1]), 0.)) < 10.
    assert routes.CAMP_RAMP_CREST not in ramp.points
    assert all(x >= .49 for x, y in ramp.points[1:] if y < .57)
    assert min(routes.segment_progress((.46748, .53447), a, b)["deviation"]
               for a, b in zip(ramp.points, ramp.points[1:])) > .025
    assert routes.distance(ramp.end, (.49757, .50243)) < .001
    assert all(0 < vertex < len(legs[leg-1].points) for leg, vertex in camp_drive.WAIT_POINTS)


def test_full_route_clears_bridge_drums_and_central_red_wall():
    legs = routes.build_demo_route()
    shallows, bridge, south = legs[7], legs[8], legs[12]
    assert min(y for _, y in shallows.points) <= .241
    assert 145 < routes.bearing_deg(bridge.points[1], bridge.points[2]) < 157
    for leg, obstacle, clearance in [(bridge, (.848,.313), .012), (south, (.493,.664), .015),
                                     (legs[5], (.178,.300), .028),
                                     (legs[15], (.436,.446), .018), (legs[15], (.419,.538), .016),
                                     (legs[15], (.412,.558), .015), (legs[16], (.412,.558), .020),
                                     (legs[16], (.416,.578), .016), (legs[16], (.453,.596), .013)]:
        assert min(routes.segment_progress(obstacle, a, b)['deviation']
                   for a, b in zip(leg.points, leg.points[1:])) >= clearance
    assert {(9,2), (13,2), (13,9)} <= camp_drive.WAIT_POINTS
    assert bridge.points[2] == routes.CAMP_NORTHEAST_BRIDGE_STOP
    assert legs[15].end == routes.CAMP_RAMP_TURN
    assert not any(leg == 17 for leg, vertex in camp_drive.WAIT_POINTS)


def test_north_loop_reacquires_a_real_turn_without_following_one_bad_arrow():
    car = camp_drive.CampCar(None, None, (.40,.219), 287.)
    car.observe_heading(43., .15, 10.)
    assert car.heading == 287.
    car.observe_heading(286., .15, 10.15)
    assert car.heading == 286.
    car.observe_heading(42., .15, 11.)
    car.observe_heading(44., .15, 11.15)
    assert car.heading == 44. and car.yaw_rate == 0.
    north = routes.build_demo_route()[4]
    fix = routes.path_progress((.4023,.2191),north.points[:11])
    assert fix['deviation'] < .055 and fix['segment_index'] + 1 == 7


@pytest.mark.parametrize("clears_shoulder", [False, True])
async def test_north_road_requires_measured_clearance_after_longer_reverses(monkeypatch, clears_shoulder):
    leg = routes.build_demo_route()[4]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None,
                             (.352, .237), 213.)
    parked_poses = [((.353, .237), 209.), ((.347, .241), 258.), ((.351, .240), 273.),
                    ((.367, .193), 260.) if clears_shoulder else ((.357, .240), 284.)]
    attempts = []

    async def back(parked, heading, axis, *, stop_at, seconds):
        old = parked.position[axis]
        parked.position, parked.heading = parked_poses[len(attempts)]
        attempts.append((heading, seconds))
        assert .017 <= abs(stop_at - old) <= .045

    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    rejoin, used = await camp_drive.back_onto_north_road(car, leg.points, 1, 10, 0, 4)
    assert used == 4
    assert attempts[0][0] == 213.
    assert [seconds for _, seconds in attempts] == [1.0, 1.5, 2.6, 3.8]
    if clears_shoulder:
        assert rejoin == 8
    else:
        assert rejoin is None


async def test_north_return_uses_a_stopped_fix_and_lower_speed_before_the_bend(monkeypatch):
    leg = routes.build_demo_route()[4]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, (.442, .191), 267.)
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))

    async def stopped_map():
        car.position, car.heading = (.433, .191), 271.

    car.relocalize = AsyncMock(side_effect=stopped_map)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), 6, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.keys.await_args.args[1] <= 22.
    assert car.keys.await_args.kwargs["reverse"] is False


@pytest.mark.parametrize(("notice","code"), [
    ("账号已在其他设备登陆，此客户端被强制下线","account_in_use"),
    ("此客户端被强制下线","overworld_v2_driver_hud_lost"),
])
async def test_camp_hud_loss_reads_the_notice_once_and_keeps_the_same_frame(notice,code):
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), capture_evidence=AsyncMock(return_value="scene.png"))
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((1080,1920,3), np.uint8)))
    async def read_notice(*_args, **_kwargs):
        game.browser.input.release.assert_awaited()
        return [TextHit(notice,.99,.5,.5,.32,.03)]
    game.texts = AsyncMock(side_effect=read_notice)
    tiles = {name: np.zeros((h,w,3),np.uint8) for name,(_,_,w,h) in [("map",camp_drive.MINIMAP),("speed",camp_drive.METER)]}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.__getitem__)))
    car = camp_drive.CampCar(game,source,(.131,.448),180.)
    car.last_hud -= 3.
    with pytest.raises(camp_drive.TaskError) as failure:
        await car.measure()
    assert failure.value.code == code and failure.value.details["position"] == car.position
    if code == "account_in_use":
        game.texts.assert_awaited_once_with(camp_drive.NOTICE_REGION, fresh=True)
        assert failure.value.status == "waiting_login" and failure.value.details["scene"] == "scene.png"
    else:
        assert [c.args[0] for c in game.texts.await_args_list] == [
            camp_drive.NOTICE_REGION, camp_drive.DRIVE_HELP_ROI, camp_drive.DRIVE_HELP_ROI,
        ]
        assert failure.value.details["evidence"] == "scene.png"
    assert game.capture_evidence.await_args.kwargs == {"fresh": False, "required": True}


@pytest.mark.parametrize("digits_visible", [True, False])
async def test_obscured_meter_reanchors_once_from_fresh_digits_or_driver_controls(digits_visible):
    labels = [TextHit(s, .99, .9, .7, .06, .02) for s in ("下车", "刹车")]
    pixels = np.zeros((1080,1920,3), np.uint8)
    if digits_visible:
        x,y,w,h = camp_drive.METER
        pixels[y:y+h,x:x+w] = cv2.imread(str(Path(__file__).parent / "fixtures/overworld_v2/camp_foliage_meter.png"))
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda message: None),
                           frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
                           texts=AsyncMock(side_effect=[[], []] if digits_visible else [[], labels, []]),
                           capture_evidence=AsyncMock(return_value="hud.png"))
    regions = {"speed": camp_drive.METER, "map": camp_drive.MINIMAP}
    tiles = {name: np.zeros((h,w,3), np.uint8) for name,(_,_,w,h) in regions.items()}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.__getitem__)))
    car = camp_drive.CampCar(game, source, (.139,.362), 188.)
    car.relocalize = AsyncMock()
    car.last_hud -= 3.
    assert await car.measure() is None
    car.relocalize.assert_awaited_once()
    game.browser.input.release.assert_awaited_once()
    with pytest.raises(camp_drive.TaskError, match="驾驶仪表") as lost:
        await car.measure()
    assert lost.value.details["evidence"] == "hud.png"
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize("map_pose", [None, {"position": (.169, .295), "heading": 198.}])
async def test_interrupted_drive_keeps_the_waypoint_and_source_of_its_position(monkeypatch,map_pose):
    leg = routes.build_demo_route()[5]
    position = (.174, .297)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()))
    source = SimpleNamespace(set_extra_regions=lambda *_args, **_kwargs: None, close=AsyncMock())
    monkeypatch.setattr(camp_drive, "VideoTileSource", lambda *_args, **_kwargs: source)
    details = {"leg_index": None, "waypoint_index": None, "position": None, "evidence": "braking.png"}
    if map_pose:
        details.update(map_pose=map_pose, position=map_pose["position"])
    error = camp_drive.TaskError("overworld_v2_reverse_stop", "制动中断", details=details)
    monkeypatch.setattr(camp_drive.CampCar, "measure", AsyncMock(side_effect=error))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(camp_drive.TaskError) as raised:
        await camp_drive.cruise_circuit(game, [leg], start_position=position, initial_heading=203., first_waypoint=4)
    assert raised.value is error
    assert (details["leg_index"], details["waypoint_index"], details["target"]) == (6, 4, leg.points[4])
    assert details["evidence"] == "braking.png"
    if map_pose:
        assert details["position"] == map_pose["position"] and "last_driving_pose" not in details
    else:
        assert details["position"] == position and details["last_driving_pose"] == {"position": position, "heading": 203.}
        assert "map_pose" not in details
    game.browser.input.release.assert_awaited_once()
    source.close.assert_awaited_once()


async def test_car_keeps_power_until_it_crosses_the_ramp_lip(monkeypatch):
    leg = routes.build_demo_route()[-1]
    crest = leg.points.index(routes.CAMP_SOUTH_RAMP_CREST)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.539, .6087), 0.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), crest, True, 2)
    aim, speed = car.keys.await_args.args
    assert abs(routes.angle_diff_deg(aim, 0.)) < 10. and speed == 28.
    assert car.keys.await_args.kwargs["reverse"] is False


async def test_south_ramp_turn_finishes_on_dirt_and_runs_straight_over_crest(monkeypatch):
    leg = routes.build_demo_route()[-1]
    bend = routes.CAMP_SOUTH_RAMP_BEND
    assert min(y for _, y in bend) >= .639
    for obstruction in ((.492, .661), (.536, .654)):
        assert min(routes.segment_progress(obstruction, a, b)["deviation"]
                   for a, b in zip(bend, bend[1:])) >= .009
    before_crest = routes.CAMP_SOUTH_RAMP_STRAIGHT[:-1]
    assert all(abs(x - routes.CAMP_SOUTH_RAMP_CREST[0]) < .002 for x, _ in before_crest)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.536, .605), 4.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_SOUTH_RAMP_CREST), True, 2)
    aim, speed = car.keys.await_args.args
    assert 0. <= aim <= 14. and speed == 28.


async def test_south_road_passes_the_rock_on_the_right_before_turning_left(monkeypatch):
    leg = routes.build_demo_route()[-1]
    index = leg.points.index(routes.CAMP_SOUTH_ROCK_EXIT)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.449, .646), 121.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, True, 5)
    assert car.waypoint == (leg, index)
    aim, speed = car.keys.await_args.args
    assert 140. <= aim <= 170. and speed == 20.
    assert not camp_drive.passed_bend((.454, .645), leg.points[index-1], leg.points[index], leg.points[index+1], .016)


async def test_blocked_rock_lengthens_reverse_until_stopped_map_shows_clearance(monkeypatch):
    car = SimpleNamespace(position=(.454, .645), heading=133., game=SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)))
    samples = iter([(.453, .644), (.452, .644), (.428, .620)])

    async def reverse(_car, nose, axis, *, stop_at, seconds):
        assert axis == 0 and nose == 133. and stop_at < car.position[0]
        car.position = next(samples)

    drive = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive, "back_to_clearance", drive)
    used, strikes = await camp_drive.reverse_past_obstacle(car, (.479, .654), 1, 5, 1, south_rock=True)
    assert (used, strikes) == (3, 3)
    assert [call.kwargs["seconds"] for call in drive.await_args_list] == [1.6, 2.5, 3.5]


@pytest.mark.parametrize(("position", "heading", "expected_target"), [
    ((.448, .676), 140., routes.CAMP_SOUTH_ROCK_EXIT),
    ((.466, .680), 66., routes.CAMP_SOUTH_RAMP_BEND[0]),
    ((.474, .660), 334., routes.CAMP_SOUTH_RAMP_BEND[1]),
])
async def test_south_road_rejoins_eastward_from_outside_of_bend(monkeypatch, position, heading, expected_target):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_SOUTH_ROCK_EXIT), True, 5)
    assert car.waypoint == (leg, leg.points.index(expected_target))
    aim, speed = car.keys.await_args.args
    assert 55. <= aim <= 90. and speed <= 20.


async def test_reverse_that_clears_first_time_keeps_normal_duration(monkeypatch):
    car = SimpleNamespace(position=(.4, .6), heading=90., game=SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)))
    tap = AsyncMock()
    monkeypatch.setattr(camp_drive, "recover_from_stuck", tap)
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.387, .6)))
    assert await camp_drive.reverse_past_obstacle(car, (.45, .6), 1, 5, 1) == (1, 1)
    assert tap.await_args.kwargs["reverse_sec"] == .90


async def test_northeast_reverse_rolls_clear_of_the_rock_before_steering(monkeypatch):
    leg = routes.build_demo_route()[13]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.605, .441), 297.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    for speed in (0., 7.):
        car.speed = speed
        with pytest.raises(RuntimeError, match="command"):
            await camp_drive.drive_leg(car, leg, (), len(leg.points)-1, False, 2)
        aim, _ = car.keys.await_args.args
        assert car.keys.await_args.kwargs == {"reverse": True}
        if speed == 0.:
            assert aim == car.heading
        else:
            assert aim < car.heading - 10.


@pytest.mark.parametrize(("point", "heading"), [((.606, .448), 325.), ((.625, .468), 278.)])
async def test_northeast_reverses_toward_dirt_before_picking_up_speed(monkeypatch, point, heading):
    leg = routes.build_demo_route()[13]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("reverse"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="reverse"):
        await camp_drive.drive_leg(car, leg, (), len(leg.points)-1, False, 5)
    aim, speed = car.keys.await_args.args
    assert car.keys.await_args.kwargs["reverse"] and speed <= 13.
    assert 238. < aim < 270.  # Rear travels east and north, away from the brick wall.


@pytest.mark.parametrize("escapes", [False, True])
async def test_stalled_reverse_at_yellow_wall_uses_physical_moves_for_each_retry(monkeypatch, escapes):
    leg = routes.build_demo_route()[13]
    index = leg.points.index(routes.CAMP_NORTHEAST_BAY)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), capture_evidence=AsyncMock(return_value="scene"),
                           last_parked_world_map=(0, None, "map"))
    car = camp_drive.CampCar(game, None, (.62459, .46752), 278.)
    elapsed = 0.
    directions = []
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def pull(car, aim, *, travel, seconds):
        directions.append(aim)
        assert travel >= .020 and seconds >= 4.
        if escapes and len(directions) == 2:
            car.position = (.612, .453)
    async def measure(*, reverse):
        assert reverse
        if car.position == (.612, .453):
            car.position = routes.CAMP_NORTHEAST_BAY
        return "zero"
    car.measure, car.relocalize, car.wait_at_stop = measure, AsyncMock(), AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time_ns=lambda: 123))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", pull)
    if escapes:
        result = await camp_drive.drive_leg(car, leg, (), index, False, 5)
        assert result.completed and result.stuck_recoveries == 2 and directions == [310., 278.]
        car.wait_at_stop.assert_awaited_once()
    else:
        with pytest.raises(camp_drive.TaskError, match="仍未接回"):
            await camp_drive.drive_leg(car, leg, (), index, False, 5)
        assert directions == [310., 278., 310., 278., 310.]
        car.wait_at_stop.assert_not_awaited()


@pytest.mark.parametrize(("start", "heading"), [((.643, .442), 203.), ((.669, .430), 309.),
                                                  ((.745, .476), 297.)])
async def test_overshot_or_sideways_northeast_car_uses_forward_gear_to_rejoin(monkeypatch, start, heading):
    leg = routes.build_demo_route()[13]
    index = leg.points.index(routes.CAMP_NORTHEAST_BAY)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()))
    car = camp_drive.CampCar(game, None, start, heading)
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(return_value=1)
    async def measure(*, reverse=False):
        if not reverse:
            # Forward gear while facing west physically reduces the eastward overshoot.
            assert car.keys.await_args.kwargs.get("reverse", False) is False
            assert 234. <= car.keys.await_args.args[0] <= 306.
            car.position = (car.position[0] - .006, .447)
            car.heading = 270.
        elif car.relocalize.await_count:
            if car.keys.await_args.kwargs.get("reverse", False):
                car.position = (car.position[0] + .006, .447)
        return "1-9"
    async def stop(*_, allow_reverse_correction):
        assert allow_reverse_correction
        if car.position == start:
            return False
        assert abs(car.position[0] - routes.CAMP_NORTHEAST_BAY[0]) <= .012
    car.measure, car.wait_at_stop = measure, AsyncMock(side_effect=stop)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), index, False, 5)
    assert result.completed and result.stuck_recoveries == 1
    car.relocalize.assert_awaited_once()
    gears = [c.kwargs.get("reverse", False) for c in car.keys.await_args_list]
    assert gears == sorted(gears) and {True, False} == set(gears)
    assert car.wait_at_stop.await_count == 2


async def test_northeast_uses_parked_lane_and_position_before_crediting_stop(monkeypatch):
    leg = routes.build_demo_route()[13]
    index = leg.points.index(routes.CAMP_NORTHEAST_BAY)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, frame),
                           capture_evidence=AsyncMock(return_value="frame"))
    car = camp_drive.CampCar(game, None, routes.CAMP_NORTHEAST_BAY, 281.)
    poses = [((.643, .442), 203.), ((.669, .430), 309.), ((.745, .476), 297.), ((.6431, .4511), 273.)]
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(side_effect=poses))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=frame))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    for position, _ in poses:
        await car.wait_at_stop(leg, index)
        assert game.camp_waits[-1]["map_pose"]["position"] == position
    assert len(game.camp_waits) == len(poses)
    assert game.camp_waits[2]["position_error"] > .045


@pytest.mark.parametrize(("point", "heading", "expected"), [
    ((.398, .391), 203., "shift"), ((.453, .395), 203., "drive"), ((.411, .383), 265., "drive"),
])
async def test_northwest_shifts_on_first_southwest_pass_at_crates(monkeypatch, point, heading, expected):
    leg = routes.build_demo_route()[14]
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=AsyncMock())), None, point, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("drive"))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(side_effect=RuntimeError("shift")))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match=expected):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_NORTHWEST_PIVOT), False, 2)


async def test_northwest_backs_straight_from_parked_map_then_east_of_the_sign(monkeypatch):
    leg = routes.build_demo_route()[14]
    pivot = leg.points.index(routes.CAMP_NORTHWEST_PIVOT)
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, leg.points[pivot], 216.)
    async def parked_fix():
        car.position, car.heading = (.417, .402), 281.
    samples = iter([(.418, .402), (.425, .401), (.431, .400), (.439, .385), (.445, .371)])
    async def measure(*, reverse):
        if reverse:
            car.position = next(samples)
            car.speed = 10.
        return "1-9"
    commands = []
    async def keys(aim, speed, *, reverse):
        assert reverse and speed <= 15.
        commands.append(aim)
        if len(commands) == 5:
            raise RuntimeError("past sign")
        return 1
    car.relocalize, car.measure, car.keys = AsyncMock(side_effect=parked_fix), measure, keys
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="past sign"):
        await camp_drive.drive_leg(car, leg, (), pivot, False, 5)
    car.relocalize.assert_awaited_once()
    assert commands[:2] == [281., 281.]
    assert 195. < commands[2] < 235. and 195. < commands[3] < 235.
    assert 125. < commands[4] < 150.


async def test_departing_northeast_bay_aims_outside_the_stone_before_accelerating(monkeypatch):
    leg = routes.build_demo_route()[14]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.620, .440), 281.)
    car.speed = 33.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), 3, True, 2)
    aim, speed = car.keys.await_args.args
    # Keep the nose right of the stone without cutting across the lamp post.
    assert 283. < aim % 360. < 305.
    assert speed <= 19. and not car.keys.await_args.kwargs["reverse"]


async def test_westbound_car_reverses_east_to_measured_clearance(monkeypatch):
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()))
    car = camp_drive.CampCar(game, None, (.604, .441), 278.)
    car.keys = AsyncMock()
    car.relocalize = AsyncMock()
    samples = iter((.611, .622, .636))
    async def measure(*, reverse):
        assert reverse
        car.position = (next(samples), .441)
    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    await camp_drive.back_to_clearance(car, car.heading, axis=0, stop_at=.635)
    assert car.keys.await_count == 3
    car.keys.assert_awaited_with(278., 16., reverse=True)
    car.relocalize.assert_awaited_once()


async def test_northwest_sign_recovery_rejoins_the_approach_before_reversing_down_the_lane(monkeypatch):
    leg = routes.build_demo_route()[14]
    sign = (.42571, .38178)
    approach = leg.points.index(routes.CAMP_NORTHWEST_APPROACH)
    bends = leg.points[approach:-1]
    assert min(routes.segment_progress(sign, a, b)["deviation"] for a, b in zip(bends, bends[1:])) > .017
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, sign, 293.)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def back(_car, heading, axis, *, stop_at):
        assert (heading, axis, stop_at) == (293., 0, .451)
        car.position = (.449, .399)
    async def measure(*, reverse):
        assert not reverse
        if car.position != sign:
            assert car.waypoint == (leg, approach)
            raise RuntimeError("rejoined")
        return "0"
    car.measure, car.relocalize = measure, AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), 11, False, 2)


async def test_blocked_northwest_reverse_pulls_clear_then_resumes_the_same_stop(monkeypatch):
    leg = routes.build_demo_route()[14]
    index = leg.points.index(routes.CAMP_NORTHWEST_BAY)
    sign = (.432, .382)
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, sign, 174.)
    car.relocalize = AsyncMock()
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def pull(parked, aim, *, travel, seconds):
        parked.relocalize.assert_awaited_once()
        assert parked.position == sign and (aim, travel, seconds) == (145., .026, 4.)
        parked.position = (.444, .402)
    async def measure(*, reverse):
        assert reverse and car.waypoint == (leg, index)
        if car.position != sign:
            raise RuntimeError('resumed original reverse')
        return 'zero'
    car.measure = measure
    monkeypatch.setattr(camp_drive, 'time', SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(camp_drive.asyncio, 'sleep', tick)
    monkeypatch.setattr(camp_drive, 'pull_forward_from_reverse', pull)
    with pytest.raises(RuntimeError, match='resumed original reverse'):
        await camp_drive.drive_leg(car, leg, (), index, False, 2)


@pytest.mark.parametrize("budget", [1, 2, 3, 4, 5, 10])
async def test_northwest_sign_uses_only_available_attempts_when_first_pull_turns_in_place(monkeypatch, budget):
    leg = routes.build_demo_route()[14]
    index = leg.points.index(routes.CAMP_NORTHWEST_BAY)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), capture_evidence=AsyncMock(return_value="scene"),
                           last_parked_world_map=(0, None, "map"))
    car = camp_drive.CampCar(game, None, (.432, .382), 162.)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    actions = []
    async def pull(car, aim, *, travel, seconds):
        actions.append(("forward", aim, travel, seconds))
        if len(actions) == 1:
            car.position, car.heading = (.433, .382), 149.
        elif len(actions) == 2:
            car.position, car.heading = (.429, .387), 211.
        elif len(actions) == 5 and budget == 5:
            car.position = routes.CAMP_NORTHWEST_BAY
    async def back(car, aim, axis, *, stop_at, seconds):
        assert axis == 0
        actions.append(("reverse", aim, stop_at, seconds))
    car.wait_at_stop = AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time_ns=lambda: 123))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", pull)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    if budget != 5:
        with pytest.raises(camp_drive.TaskError, match="西北支路倒车受阻"):
            await camp_drive.drive_leg(car, leg, (), index, False, budget)
        car.wait_at_stop.assert_not_awaited()
    else:
        result = await camp_drive.drive_leg(car, leg, (), index, False, budget)
        assert result.completed and result.stuck_recoveries == 5
        car.wait_at_stop.assert_awaited_once_with(leg, index, allow_reverse_correction=True)
    expected = [("forward", 145., .026, 4.), ("forward", 205., .036, 6.), ("forward", 211., .035, 6.)]
    expected += [("reverse", 250., .448, 6.), ("forward", 179., .036, 6.)] * 4
    assert actions == expected[:budget]


async def test_northwest_small_reverse_correction_brakes_before_passing_the_demonstration_stop(monkeypatch):
    leg = routes.build_demo_route()[14]
    index = leg.points.index(routes.CAMP_NORTHWEST_BAY)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.431, .355), 170.)
    car.measure = AsyncMock(return_value="1-9")
    async def wait(leg, index, *, allow_reverse_correction):
        if allow_reverse_correction:
            car.position = (.430, .373)
            return False
        assert car.position == (.436, .350)
    async def creep(aim, desired, *, reverse):
        assert reverse and desired <= 6. and 150. < aim < 185.
        car.position = (.436, .350)
        return 1
    car.wait_at_stop = AsyncMock(side_effect=wait)
    car.keys = AsyncMock(side_effect=creep)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), index, False, 3)
    assert result.completed and car.wait_at_stop.await_count == 2
    car.keys.assert_awaited_once()


@pytest.mark.parametrize("point", [(.4405, .3535), (.4411, .3537), (.438, .357), (.442, .369),
                                  (.45314532068387303, .3633389240438754)])
async def test_northwest_shoulder_holds_then_departs_without_more_reverse(monkeypatch, point):
    leg = routes.build_demo_route()[14]
    index = leg.points.index(routes.CAMP_NORTHWEST_BAY)
    parked = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, parked),
                           capture_evidence=AsyncMock(side_effect=lambda label, **_: label))
    east_shoulder = point[0] > .449
    heading = 128.5 if east_shoulder else 140.
    car = camp_drive.CampCar(game, None, point, heading)
    if east_shoulder:
        car.speed = 13.
    now = 100.
    async def tick(dt):
        nonlocal now
        now += dt
    async def map_fix(_):
        await tick(2.)
        return point, heading
    car.keys = AsyncMock()
    car.measure = AsyncMock(return_value="zero")
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, time_ns=lambda: int(now*1e9)))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", map_fix)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=parked))
    result = await camp_drive.drive_leg(car, leg, (), index, False, 5)
    parked_stop, = game.camp_waits
    assert result.completed and result.position == point and parked_stop["map_pose"]["position"] == point
    assert parked_stop["nearby_stop"] and parked_stop["stationary_seconds"] == pytest.approx(6.)
    assert game.patrol_map_relocalizations == 1
    car.keys.assert_not_awaited()
    car.keys.reset_mock()
    west = routes.build_demo_route()[15]
    car.keys.side_effect = RuntimeError("depart")
    with pytest.raises(RuntimeError, match="depart"):
        await camp_drive.drive_leg(car, west, (), 1, False, 5)
    assert not car.keys.await_args.kwargs["reverse"]
    if east_shoulder:
        assert 190. < car.keys.await_args.args[0] % 360. < 225.


async def test_west_row_leaves_the_recorded_inner_stop_east_of_the_blocked_car(monkeypatch):
    leg = routes.build_demo_route()[15]
    start = (.435175, .358829)
    blocked = (.429319, .380033)
    car = camp_drive.CampCar(SimpleNamespace(), None, start, 163.)
    car.measure = AsyncMock(return_value="0")
    car.keys = AsyncMock(side_effect=RuntimeError("depart"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="depart"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    aim, speed = car.keys.await_args.args
    assert 145. < aim % 360. < 175. and speed <= 15.
    assert not car.keys.await_args.kwargs["reverse"]
    assert routes.segment_progress(blocked, start, leg.points[1])["deviation"] > .012
    assert leg.points[1][1] > blocked[1] and leg.points[2][0] < leg.points[1][0]


@pytest.mark.parametrize("point", [(.4532, .3946), (.470, .363), (.453, .335)])
def test_westward_pivot_and_adjacent_yards_are_outside_reverse_stop(point):
    assert not camp_drive.in_northwest_branch(point)


@pytest.mark.parametrize("retreat_y,can_turn", [(.199, True), (.167, False)])
async def test_north_outer_rock_turns_right_only_after_verified_clearance(monkeypatch, retreat_y, can_turn):
    leg = routes.build_demo_route()[3]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, (.336, .165), 20.)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def back(*args, **kwargs):
        car.position, car.heading = (.324, retreat_y), 25.
    async def measure(*, reverse):
        if car.position[0] == .324:
            raise RuntimeError("next control cycle")
        return "0"
    car.measure, car.relocalize = measure, AsyncMock()
    forward = AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", forward)
    with pytest.raises(RuntimeError, match="next control cycle"):
        await camp_drive.drive_leg(car, leg, (), 10, False, 2)
    if can_turn:
        assert 20. < routes.angle_diff_deg(forward.await_args.args[1], car.heading) < 50.
    else:
        forward.assert_not_awaited()


@pytest.mark.parametrize("after,clear", [((.452,.798), True), ((.448,.777), False)])
async def test_south_entry_straight_reverse_requires_measured_clearance(monkeypatch, after, clear):
    leg = routes.build_demo_route()[11]
    start = (.448178, .777226)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None), capture_evidence=AsyncMock(return_value="blocked.png"),
                           last_parked_world_map=(0, None, object()))
    car = camp_drive.CampCar(game, None, start, 344.5)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def retreat(car, heading, axis, *, stop_at, seconds=None):
        if axis == 1:
            assert (heading, stop_at, seconds) == (344.5, .800, 5.)
            car.position = after
        else:
            assert (heading, stop_at) == (311., .463)
    async def measure(*, reverse):
        if clear and car.position == after:
            assert car.waypoint == (leg, 9)
            raise RuntimeError("rejoined")
        return "0"
    car.measure, car.relocalize = measure, AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time_ns=lambda: 1))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    back = AsyncMock(side_effect=retreat)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    if clear:
        with pytest.raises(RuntimeError, match="rejoined"):
            await camp_drive.drive_leg(car, leg, (), 11, False, 2)
    else:
        with pytest.raises(camp_drive.TaskError, match="中央南入口乱石"):
            await camp_drive.drive_leg(car, leg, (), 11, False, 2)
        assert game.capture_evidence.await_count == 2
    assert back.await_count == 2


async def test_southwest_barracks_rejoins_the_dirt_after_a_measured_retreat(monkeypatch):
    leg = routes.build_demo_route()[1]
    shoulder = (.15536, .83080)
    assert min(routes.segment_progress(shoulder, a, b)["deviation"]
               for a, b in zip(leg.points[3:], leg.points[4:])) > .012
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, shoulder, 325.)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def back(_car, heading, axis, *, stop_at):
        assert (heading, axis, stop_at) == (325., 1, .854)
        car.position = (.168, .851)
    async def measure(*, reverse):
        assert not reverse
        if car.position != shoulder:
            assert car.waypoint == (leg, 5) and leg.points[5][1] > .848
            raise RuntimeError("rejoined on dirt")
        return "0"
    car.measure, car.relocalize = measure, AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    with pytest.raises(RuntimeError, match="rejoined on dirt"):
        await camp_drive.drive_leg(car, leg, (), 7, False, 2)


@pytest.mark.parametrize("actual_y,cleared", [(.493, True), (.462, False)])
async def test_northbound_verge_rejoins_only_after_measured_reverse(monkeypatch, actual_y, cleared):
    leg = routes.build_demo_route()[13]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None), capture_evidence=AsyncMock(return_value="verge.png"),
                           last_parked_world_map=(0, None, object()))
    car = camp_drive.CampCar(game, None, (.62355, .45995), 6.)
    elapsed = 0.
    async def tick(_):
        nonlocal elapsed
        elapsed += 4.
    async def back(_car, heading, axis, *, stop_at):
        assert (heading, axis, stop_at) == (14., 1, .497)
        car.position = (.615, actual_y)
    async def measure(*, reverse):
        assert not reverse
        if car.position[1] == actual_y:
            assert car.waypoint == (leg, 4)
            raise RuntimeError("rejoined")
        return "0"
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time_ns=lambda: 1))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    retreat = AsyncMock(side_effect=back)
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    car.measure = measure
    car.relocalize = AsyncMock()
    if cleared:
        with pytest.raises(RuntimeError, match="rejoined"):
            await camp_drive.drive_leg(car, leg, (), 5, False, 2)
    else:
        with pytest.raises(camp_drive.TaskError, match="红砖房右侧路肩") as failure:
            await camp_drive.drive_leg(car, leg, (), 5, False, 2)
        assert failure.value.details["map_pose"]["position"] == (.615, actual_y)
    retreat.assert_awaited_once()


async def test_central_parking_keeps_six_seconds_in_the_world_after_braking(monkeypatch):
    elapsed = 0.
    events = []
    leg = routes.build_demo_route()[-1]
    frame = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), dtype=np.uint8))
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), capture_evidence=AsyncMock(return_value="end.png"))
    async def brake(_game, key):
        events.append(key)
    async def wait(seconds):
        nonlocal elapsed
        events.append(seconds)
        elapsed += seconds
    monkeypatch.setattr(workflow, "_brake_to_rest", brake)
    monkeypatch.setattr(workflow, "asyncio", SimpleNamespace(sleep=wait))
    monkeypatch.setattr(workflow, "time", SimpleNamespace(monotonic=lambda: elapsed, time=lambda: 1000. + elapsed,
                                                         time_ns=lambda: 1006000000000))
    monkeypatch.setattr(workflow, "stopped_police_meter", lambda _: True)
    result = await workflow.wait_at_central_parking(game, leg, leg.end)
    assert events == ["Space", 6.]
    assert result["maneuver"] == "final_stop" and result["evidence"] == "end.png"
    assert result["completed_utc_epoch"] - result["stopped_utc_epoch"] == result["stationary_seconds"] == 6.
    game.frame.assert_awaited_once_with(fresh=True)


@pytest.mark.parametrize("retreat,entry", [((.397, .588), 0), ((.396, .624), 1), ((.408, .625), 2)])
async def test_south_ramp_replaces_only_a_blocked_west_approach_before_its_stop(monkeypatch, retreat, entry):
    leg = routes.build_demo_route()[-1]
    # An explicitly supplied older west approach can still use its recovery.
    leg = camp_drive.replace(leg, points=(leg.start, (.400,.588), (.413,.597), (.426,.595),
                                          (.440,.585), (.454,.579), routes.CAMP_RAMP_CREST, leg.end))
    game = SimpleNamespace(camp_waits=[], ctx=SimpleNamespace(log=lambda *_: None))
    car = camp_drive.CampCar(game, None, (.416, .578), 96.)
    error = camp_drive.TaskError("overworld_v2_route_blocked", "west rubble", details={
        "map_pose": {"position": car.position}, "waypoint_index": 3, "evidence": "west.png"})
    async def back(_car, *_args, **_kwargs):
        car.position = retreat
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    drive = AsyncMock(return_value="completed")
    monkeypatch.setattr(camp_drive, "drive_leg", drive)
    assert await camp_drive.drive_south_ramp_if_blocked(car, leg, error, 2) == "completed"
    _, alternate, following, first, final, _ = drive.await_args.args
    assert alternate.index == 17 and alternate.start == car.position and alternate.end == leg.end
    assert alternate.points[1] == routes.CAMP_SOUTH_RAMP[entry]
    assert first == 1 and final and following == ()
    crest = alternate.points.index(routes.CAMP_SOUTH_RAMP_CREST)
    assert .499 < alternate.points[crest][0] < .575
    assert abs(routes.angle_diff_deg(routes.bearing_deg(*alternate.points[crest-1:crest+1]), 0.)) < 10
    assert game.camp_ramp_detour["west_approach"]["evidence"] == "west.png"
    assert game.camp_ramp_detour["final_waypoint"] == len(alternate.points) - 1
    game.camp_waits.append({"leg": 17, "waypoint": 6})
    with pytest.raises(camp_drive.TaskError, match="west rubble"):
        await camp_drive.drive_south_ramp_if_blocked(car, leg, error, 2)
    drive.assert_awaited_once()


async def test_south_ramp_brakes_at_its_own_crest_and_keeps_power_on_the_incline(monkeypatch):
    leg = routes.build_demo_route()[-1]
    crest = leg.points.index(routes.CAMP_SOUTH_RAMP_CREST)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.539, .618), 0.)
    car.measure = AsyncMock(return_value="1-9")
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    car.wait_at_stop = AsyncMock(side_effect=RuntimeError("dwell"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="command"):
        await camp_drive.drive_leg(car, leg, (), crest, True, 2)
    aim, speed = car.keys.await_args.args
    assert abs(routes.angle_diff_deg(aim, 0.)) < 10. and speed == 28.
    car.position = routes.CAMP_SOUTH_RAMP_CREST
    with pytest.raises(RuntimeError, match="dwell"):
        await camp_drive.drive_leg(car, leg, (), crest, True, 2)
    car.wait_at_stop.assert_awaited_once_with(leg, crest, allow_reverse_correction=True)


async def test_open_road_keeps_accelerator_held_across_frames():
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add),
                          key_up=AsyncMock(side_effect=held.remove))
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.5, .5), 0.)
    await car.keys(0., 37.)
    car.speed = 30.
    await car.keys(0., 37.)
    assert held == {"w"}
    ctl.key_down.assert_awaited_once_with("w")
    ctl.key_up.assert_not_awaited()


async def test_central_parking_releases_throttle_before_the_checkpoint_photo(monkeypatch):
    leg = routes.build_demo_route()[-1]
    control = SimpleNamespace(release=AsyncMock())
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=control)), None, leg.end, 0.)
    car.measure = AsyncMock(return_value="1-9")
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    brake = AsyncMock()
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    car.game.patrol_map_relocalizations = 0
    car.game.ctx = SimpleNamespace(log=lambda _: None)
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=(leg.end, 0.)))
    result = await camp_drive.drive_leg(car, leg, (), len(leg.points)-1, True, 2)
    assert result.completed and result.stopped_map_verified and result.position == leg.end
    control.release.assert_awaited_once()
    brake.assert_awaited_once_with(car.game, "Space")


async def test_central_parking_reaches_actual_stop_after_minimap_drift(monkeypatch):
    leg = routes.build_demo_route()[-1]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, leg.end, 345.)
    car.measure = AsyncMock(return_value="1-9")
    nearby = (leg.end[0] + .055, leg.end[1])
    async def parked():
        car.position = nearby
    car.keys = AsyncMock()
    car.relocalize = AsyncMock(side_effect=parked)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), len(leg.points)-1, True, 2)
    assert result.stopped_map_verified and result.position == nearby
    car.relocalize.assert_awaited_once()
    car.keys.assert_not_awaited()


async def test_south_ramp_aims_back_into_entrance_from_east_edge(monkeypatch):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.55045,.64682), 4.)
    car.measure = AsyncMock(return_value="1-9")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_SOUTH_RAMP_STRAIGHT[0]), True, 5)
    aim, _ = car.keys.await_args.args
    assert -30. <= aim < -14.


@pytest.mark.parametrize("active", [1, 4])
async def test_police_party_uses_existing_lead_canhong_and_verifies_activation(monkeypatch,active):
    members = {1: ["翳", "浔", "薄荷", "早雾"], 2: ["真红"], 3: ["Ethan"],
               4: ["残虹", "安魂曲", "早雾", "黑羽"]}
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None), capture_evidence=AsyncMock())
    selected = active
    monkeypatch.setattr(workflow, "open_party", AsyncMock(return_value=PartyPanel(active, True)))
    focus = AsyncMock(side_effect=lambda _game, slot: PartyPanel(slot,slot == selected))
    monkeypatch.setattr(workflow, "focus_preset", focus)
    async def enable(_game, state):
        nonlocal selected
        selected = state.slot
    enable_mock = AsyncMock(side_effect=enable)
    monkeypatch.setattr(workflow, "enable_selected", enable_mock)
    async def observe(_game, *, require_full, require_active, slot):
        assert not require_full
        if require_active:
            assert slot == selected
        return {"slot": slot, "members": members[slot]}
    read = AsyncMock(side_effect=observe)
    monkeypatch.setattr(workflow, "read_party", read)
    close = AsyncMock()
    monkeypatch.setattr(workflow, "close_party", close)
    assert await workflow.verify_canhong_party(game) == {"slot": 4, "members": members[4]}
    assert [a.args[1] for a in focus.await_args_list] == ([1,2,3,4] if active == 1 else [4])
    assert enable_mock.await_count == int(active != 4)
    assert read.await_args.kwargs["require_active"]
    close.assert_awaited_once_with(game)


async def test_east_bank_does_not_hold_old_steering_while_saving_bridge_photo(monkeypatch):
    legs = routes.build_demo_route()[9:11]
    held = {"a", "w"}
    ctl = SimpleNamespace(held=held, release=AsyncMock(side_effect=held.clear))
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl))
    source = SimpleNamespace(set_extra_regions=lambda *_args, **_kw: None, close=AsyncMock())
    monkeypatch.setattr(camp_drive, "VideoTileSource", lambda *_args, **_kw: source)
    turns = []
    async def drive(car, leg, following, first, final, retries):
        turns.append(following)
        return leg
    async def checkpoint(_leg):
        assert not held
    monkeypatch.setattr(camp_drive, "drive_leg", drive)
    await camp_drive.cruise_circuit(game, legs, start_position=legs[0].start,
                                    initial_heading=180., on_leg_done=checkpoint)
    assert turns[0] == legs[1].points[1:4]
    assert (11, 2) in camp_drive.WAIT_POINTS


def test_lookahead_prepares_turn_but_keeps_wait_at_its_own_point():
    points = ((0., .25), (0., .1), (.1, .1))
    p = (0., .115)
    assert camp_drive.driving_target(p, points, 1, .05) == pytest.approx((.035, .1))
    assert camp_drive.driving_target(p, points[:2], 1, .05) == (0., .1)
    assert not camp_drive.passed_bend((.08, .23), *points, .018)


async def test_central_corners_reverse_with_correct_nose_and_clear_the_rock():
    legs = routes.build_demo_route()
    for leg in legs[12:15]:
        pivot, bay = leg.points[-2:]
        target = routes.CAMP_REVERSE_BAYS[bay]
        assert abs(routes.angle_diff_deg(routes.bearing_deg(pivot, bay) + 180., target)) < 15.
        assert routes.distance(pivot, bay) >= .035
    northeast = legs[13]
    rock = (.604, .451)
    assert min(routes.segment_progress(rock,a,b)["deviation"]
               for a,b in zip(northeast.points, northeast.points[1:])) >= .010
    verge = (.62355, .45995)
    assert min(routes.segment_progress(verge,a,b)["deviation"]
               for a,b in zip(northeast.points, northeast.points[1:])) >= .0095
    assert northeast.points[4][0] < .615 and northeast.points[5][1] < .448
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove))
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)),None,rock,313.)
    await car.keys(281., 18., reverse=True)
    assert held == {"s", "d"}


async def test_marked_stop_waits_the_same_time_with_and_without_red_screen_objects(monkeypatch):
    road = np.zeros((1080, 1920, 3), np.uint8)
    with_red = road.copy()
    with_red[312:320, 500:580] = (22, 30, 225)
    brake = AsyncMock(side_effect=[road, with_red])
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", lambda *_args, **_kwargs: None)
    sleep = AsyncMock()
    monkeypatch.setattr(camp_drive.asyncio, "sleep", sleep)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda *_: None), camp_waits=[])
    car = camp_drive.CampCar(game, None, (.4, .4), 60.)
    for _ in range(2):
        await car.wait_at_stop(routes.build_demo_route()[2], 8)
    assert brake.await_count == 2
    assert [args.args[0] for args in sleep.await_args_list] == pytest.approx([6., 6.], abs=.06)
    assert [(w["leg"], w["waypoint"]) for w in game.camp_waits] == [(3, 8), (3, 8)]


async def test_northeast_bridge_uses_crawl_speed_until_measured_east_bank(monkeypatch):
    leg = routes.build_demo_route()[8]
    exit_x, exit_y = leg.end
    samples = iter([((.852, .311), 161.), (leg.points[3], 155.), (leg.points[4], 155.),
                    ((exit_x-.002, exit_y-.004), 155.), ((exit_x+.002, exit_y+.004), 155.),
                    ((exit_x+.003, exit_y+.006), 155.)])
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, leg.points[2], 161.)
    async def measure(**_):
        car.position, car.heading = next(samples)
        return "10-19"
    def parked():
        if car.relocalize.await_count == 1:
            car.position = (exit_x-.002, exit_y-.004)
    car.measure = measure
    car.relocalize = AsyncMock(side_effect=parked)
    car.keys = AsyncMock(return_value=1)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    assert result.completed and car.relocalize.await_count == 2
    assert [event["name"] for event in result.bridge_events] == ["东北斜桥驶出"]
    assert all(speed <= 12. and abs(aim - camp_drive.NORTHEAST_BRIDGE_AXIS) <= 10.
               for (aim, speed), kwargs in car.keys.await_args_list)


@pytest.mark.parametrize(("position", "heading"), [((.888, .397), 196.), ((.868, .383), 154.)])
async def test_northeast_bridge_aborts_on_confirmed_nas_collision_without_reversing(monkeypatch, position, heading):
    leg = routes.build_demo_route()[8]
    game = SimpleNamespace(capture_evidence=AsyncMock(side_effect=["stopped.png", "map.png"]),
                           last_parked_world_map=(0, None, object()))
    car = camp_drive.CampCar(game, None, position, heading)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock()
    reverse = AsyncMock()
    monkeypatch.setattr(camp_drive, "reverse_past_obstacle", reverse)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(camp_drive.TaskError) as failure:
        await camp_drive.drive_leg(car, leg, (), 5, False, 5)
    assert failure.value.details["map_pose"] == {"position": position, "heading": heading}
    assert failure.value.details["map_evidence"] == "map.png"
    car.relocalize.assert_awaited_once()
    car.keys.assert_not_awaited()
    reverse.assert_not_awaited()


@pytest.mark.parametrize(("position", "heading", "next_index"), [
    ((.820, .721), 246., 1),
    ((.813, .720), 246., 1),
    ((.813, .720), 262., 2),
    (routes.SOUTHEAST_BRIDGE_ENTRY, 225., 1),
    (routes.SOUTHEAST_BRIDGE_ENTRY, 270., 2),
])
async def test_southeast_bridge_starts_from_a_stopped_fix_and_keeps_crawl_speed(
    monkeypatch, position, heading, next_index
):
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, routes.SOUTHEAST_BRIDGE_ENTRY, 270.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))

    async def stopped_map():
        car.position, car.heading = position, heading

    car.relocalize = AsyncMock(side_effect=stopped_map)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, next_index)
    assert car.keys.await_args.args[1] <= 12.
    aim = car.keys.await_args.args[0]
    assert abs(routes.angle_diff_deg(aim, 270.)) <= 15.


async def test_east_apron_brakes_before_leg_end_photo(monkeypatch):
    leg = routes.build_demo_route()[9]
    order = []
    async def release():
        order.append("release")
    async def brake(game, key):
        order.append(key)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(release=release)))
    car = camp_drive.CampCar(game, None, leg.end, 246.)
    car.measure = AsyncMock(return_value="10-19")
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (routes.SOUTHEAST_BRIDGE_ENTRY,), len(leg.points)-1, False, 5)
    assert result.completed and order == ["release", "Space"]


@pytest.mark.parametrize(("pose","heading"), [
    ((.822, .726), 243.), ((.833, .728), 258.), ((.801, .710), 331.), ((.816, .733), 333.),
])
async def test_offset_bridge_entry_returns_to_bank_before_forward_throttle(monkeypatch, pose, heading):
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, pose, heading)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("first forward command"))
    async def returned(car, used, limit):
        car.position, car.heading = (.846, .714), 270.
        return used + 1
    reposition = AsyncMock(side_effect=returned)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "back_to_east_apron", reposition)
    with pytest.raises(RuntimeError, match="first forward command"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    reposition.assert_awaited_once_with(car, 0, 5)
    assert car.waypoint == (leg, 1)
    assert abs(routes.angle_diff_deg(car.keys.await_args.args[0], 270.)) < 8.
    assert car.keys.await_args.kwargs["reverse"] is False


@pytest.mark.parametrize("limit", [1, 2])
async def test_bridge_retreat_requires_east_bank_stopped_fix(monkeypatch, limit):
    poses = iter([((.816, .733), 325.), ((.847, .713), 268.)])
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()),
                           last_parked_world_map=(None, None, "stopped map"),
                           capture_evidence=AsyncMock(side_effect=["scene.png", "map.png"]))
    car = camp_drive.CampCar(game, None, (.801, .710), 331.)
    car.keys = AsyncMock()
    async def measure(*, reverse):
        assert reverse
        car.position = (.855, .715)
    async def parked():
        car.position, car.heading = next(poses)
    car.measure = measure
    car.relocalize = AsyncMock(side_effect=parked)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    if limit == 1:
        with pytest.raises(camp_drive.TaskError, match="未确认倒回东岸") as exc:
            await camp_drive.back_to_east_apron(car, 0, limit)
        assert exc.value.details["map_pose"]["position"] == (.816, .733)
        assert exc.value.details["map_evidence"] == "map.png"
    else:
        assert await camp_drive.back_to_east_apron(car, 0, limit) == 2
        assert car.position == (.847, .713)
    assert car.relocalize.await_count == limit and game.browser.input.release.await_count == limit
    assert all(c.kwargs["reverse"] and abs(routes.angle_diff_deg(c.args[0], 270.)) <= 15.
               for c in car.keys.await_args_list)


def test_southeast_bridge_aims_clear_of_north_rail_and_keeps_physical_deck_check():
    # The right front wheel caught the barrier at (.795,.709). The clean
    # westbound passes between x=.782 and x=.805 measured y=.714 to .718.
    axis = camp_drive.SOUTHEAST_BRIDGE_AXIS
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course((.795, .709)), axis) < -10.
    assert abs(routes.angle_diff_deg(camp_drive.southeast_bridge_course((.795, .718)), axis)) < 2.
    assert camp_drive.unsafe_bridge_entry((.822, .726), 243.)


@pytest.mark.parametrize(("code", "budget", "reenter"), [
    ("overworld_v2_bridge_off_deck", 1, True),
    ("overworld_v2_bridge_off_deck", 0, False),
    ("no_video", 5, False),
])
async def test_bridge_stop_reenters_only_on_confirmed_off_deck_fix(monkeypatch, code, budget, reenter):
    leg = routes.build_demo_route()[10]
    entry, middle, last_bend, exit_point = leg.points[1:]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, entry, 270.)
    positions = iter([entry, entry, middle, entry, middle, last_bend, exit_point])
    async def measure(*, reverse=False):
        car.position, car.heading = next(positions), 270.
        return "zero"
    car.measure = measure
    car.relocalize = AsyncMock()
    off_deck = (.76356, .73499)
    async def stop(_leg, _index, **_kwargs):
        if car.wait_at_stop.await_count == 1:
            car.position, car.heading = off_deck, 284.
            raise camp_drive.TaskError(code, "停车地图", details={"map_evidence": "off_deck_map.png"})
    car.wait_at_stop = AsyncMock(side_effect=stop)
    async def return_to_bank(car, used, limit):
        assert car.position == off_deck and (used, limit) == (0, 1)
        car.position, car.heading = (.847, .713), 268.
        return 1
    maneuver = AsyncMock(side_effect=return_to_bank)
    monkeypatch.setattr(camp_drive, "back_to_east_apron", maneuver)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    if reenter:
        result = await camp_drive.drive_leg(car, leg, (), 1, False, budget)
        assert result.completed and result.stuck_recoveries == 1
        assert [m["name"] for m in result.bridge_events] == ["东南桥东端入口", "东南桥西端驶出"]
        assert car.wait_at_stop.await_count == 2 and maneuver.await_count == 1
    else:
        with pytest.raises(camp_drive.TaskError) as failed:
            await camp_drive.drive_leg(car, leg, (), 1, False, budget)
        assert failed.value.code == code and failed.value.details["map_evidence"] == "off_deck_map.png"
        maneuver.assert_not_awaited()


async def test_southeast_bridge_checks_the_parked_map_before_counting_stop(monkeypatch):
    from cloud_nte.runtime.browser import TaskError

    leg = routes.build_demo_route()[10]
    parked = np.zeros((1080, 1920, 3), np.uint8)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=parked))
    lookup = AsyncMock(side_effect=[((.793, .745), 311.), ((.780, .717), 271.),
                                    ((.4532, .3946), 188.), ((.428, .374), 188.), ((.428, .374), 188.),
                                    ((.426, .352), 188.), ((.539, .601), 0.), ((.610, .554), 2.)])
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", lookup)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda *_: None),
                           capture_evidence=AsyncMock(return_value="bridge.png"), last_parked_world_map=(0, None, parked),
                           patrol_map_relocalizations=0, camp_waits=[])
    car = camp_drive.CampCar(game, None, leg.points[2], 270.)
    with pytest.raises(TaskError, match="桥面之外") as error:
        await car.wait_at_stop(leg, 2)
    assert error.value.details["map_evidence"] and not game.camp_waits
    await car.wait_at_stop(leg, 2)
    assert game.camp_waits[0]["map_pose"]["position"] == (.780, .717)
    assert game.patrol_map_relocalizations == lookup.await_count == 2
    northwest = routes.build_demo_route()[14]
    index = len(northwest.points) - 1
    for _ in range(3):
        await car.wait_at_stop(northwest, index)
    assert len(game.camp_waits) == 4
    await car.wait_at_stop(northwest, len(northwest.points)-1)
    assert car.position == (.426, .352) and car.heading == 188.
    assert game.camp_waits[-1]['maneuver'] == 'reverse'
    assert game.camp_waits[-1]['map_pose']['position'] == car.position
    ramp = routes.build_demo_route()[-1]
    await car.wait_at_stop(ramp, ramp.points.index(routes.CAMP_SOUTH_RAMP_CREST))
    assert game.camp_waits[-1]['map_pose'] == {'position': (.539, .601), 'heading': 0.}
    await car.wait_at_stop(routes.build_demo_route()[13], 2)
    assert game.camp_waits[-1]['map_pose'] == {'position': (.610, .554), 'heading': 2.}


async def test_demonstrated_circuit_does_not_replay_user_recording(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import recording
    from cloud_nte.runtime.browser import TaskError

    def unexpected(*args):
        pytest.fail("a manual recording replaced the planned circuit")

    gate = {"gate": DOORSTEP.point, "heading": 357., "stopped": True}
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None))
    drive = AsyncMock(side_effect=TaskError("stopped", "test stop"))
    monkeypatch.setattr(recording, "account_recording", unexpected)
    monkeypatch.setattr(workflow, "cruise_circuit", drive)
    monkeypatch.setattr(workflow, "set_patrol_reference", AsyncMock())
    with pytest.raises(TaskError, match="test stop"):
        await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults(),
                                                     parked_gate=gate, demonstrated=True)
    _, legs = drive.await_args.args
    assert legs[0].start == DOORSTEP.point and len(legs) == 17


async def test_failed_recorded_circuit_keeps_only_reached_legs_and_clears_wanted(tmp_path, monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import camp_survey
    from cloud_nte.runtime.browser import TaskError

    @asynccontextmanager
    async def recording(game, name, video_name, *, viewer=None):
        yield tmp_path

    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), last_parked_world_map=(0, DOORSTEP.point, "frame"),
                           capture_evidence=AsyncMock(return_value="start-map.png"))
    async def failed(game, settings, *, journal, current_round, **kwargs):
        current_round["visited_legs"].append("示范门口->西南岔口")
        await journal.commit()
        raise TaskError("overworld_v2_route_blocked", "途中受阻", details={"waypoint_index": 2, "evidence": "scene.png"})

    monkeypatch.setattr(camp_survey, "import_module", lambda _: SimpleNamespace(record_game_round=recording))
    monkeypatch.setattr(camp_survey, "parked_pose", AsyncMock(return_value=(*DOORSTEP.point, 0.)))
    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", failed)
    monkeypatch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
    clear = AsyncMock(return_value={"wanted_cleared": True})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)
    with pytest.raises(TaskError, match="途中受阻"):
        await camp_survey.record_circuit(game, workflow.OverworldV2Defaults())
    receipt = json.loads((tmp_path/"receipt.json").read_text("utf-8"))
    assert receipt["visited_legs"] == ["示范门口->西南岔口"] and not receipt["passed"]
    assert receipt["stage"] == "failed" and receipt["failure"]["evidence"] == "scene.png"
    assert receipt["recovery"]["wanted_cleared"] and (tmp_path/receipt["trace"]).is_file()
    clear.assert_awaited_once_with(game, from_driver=True)

@pytest.mark.parametrize("index,position,heading,slow", [
    (8, (.478,.798), 257., True),
    (9, (.464,.799), 265., True),
    (10, (.448,.788), 344., True),
    (10, (.457,.789), 3., False),
])
async def test_south_gate_turn_adjusts_only_for_westward_approach_or_inside_drift(monkeypatch, index, position, heading, slow):
    leg = routes.build_demo_route()[11]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None))
    car = camp_drive.CampCar(game, None, position, heading)
    car.measure = AsyncMock(return_value="12")
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    async def drive(aim, desired, *, reverse):
        assert not reverse
        if slow:
            assert desired <= 9.
            assert routes.angle_diff_deg(aim, heading) > 10.
        else:
            assert desired > 9.
        raise RuntimeError("steered")
    car.keys = drive
    with pytest.raises(RuntimeError, match="steered"):
        await camp_drive.drive_leg(car, leg, (), index, False, 2)


@pytest.mark.parametrize(("position", "heading", "allowed"), [
    ((.5651, .6312), 23., True),
    ((.569, .6312), 23., False),
    ((.5651, .6312), 60., False),
    ((.5651, .620), 23., False),
])
def test_south_ramp_right_fence_runup(position, heading, allowed):
    assert camp_drive.south_ramp_runup_pose(position, heading) is allowed


@pytest.mark.parametrize(("index", "position", "heading", "low", "high"), [
    (7, (.480, .684), 356., 45., 60.),
    (7, (.481, .660), 11., 55., 70.),
    (14, (.555, .636), 50., -30., -25.),
])
async def test_south_ramp_avoids_wall_and_right_fence(monkeypatch, index, position, heading, low, high):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, True, 5)
    aim, speed = car.keys.await_args.args
    assert low <= aim <= high
    assert speed <= 12.
