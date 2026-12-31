import asyncio
import json
import math
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.party import PartyPanel
from cloud_nte.game.common.visual import TextHit, load_template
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


async def test_west_turn_uses_one_stopped_fix_before_the_maples(monkeypatch):
    leg = routes.build_demo_route()[5]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, (.222, .200), 248.)
    async def corrected():
        car.position = (.196, .214)
        car.heading = 232.
    car.relocalize = AsyncMock(side_effect=corrected)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("corrected turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="corrected turn"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint[1] in (2, 3)
    assert 182 < car.keys.await_args.args[0] % 360 < 231


@pytest.mark.parametrize(("point", "heading", "minimum", "maximum"), [
    ((.225, .215), 254., 270., 282.),  # western road, stopped on the south edge
    ((.219, .212), 266., 270., 282.),  # the previous 250° entry hit the rock
    ((.212, .211), 264., 252., 275.),
    ((.196, .214), 232., 200., 232.),  # clear, turn south
])
async def test_west_road_phases_the_turn_from_the_stopped_position(monkeypatch, point, heading, minimum, maximum):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, point, heading)
    car.relocalize = AsyncMock()
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="turn"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    car.relocalize.assert_awaited_once()
    aim, desired = car.keys.await_args.args
    assert minimum <= aim % 360. <= maximum and desired <= 18.
    assert routes.path_progress((.209, .227), leg.points[:5])["deviation"] >= .013


async def test_moving_west_entry_steers_before_the_far_bank_on_a_late_frame(monkeypatch):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.231, .209), 268.)
    car.relocalize = AsyncMock()
    async def command(**_):
        car.position, car.heading, car.speed = (.216, .208), 266., 21.
        car.update_timing(.69, .06)
        return "20+"
    car.measure = AsyncMock(side_effect=command)
    car.keys = AsyncMock(side_effect=RuntimeError("steered"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steered"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    aim, speed = car.keys.await_args.args
    assert 225. <= aim % 360. < 255. and speed <= 14.
    assert car.measure.await_count == 2


async def test_north_road_coasts_before_leaving_the_dirt(monkeypatch):
    leg, descent = routes.build_demo_route()[4:6]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.264, .193), 253.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="turn"):
        await camp_drive.drive_leg(car, leg, descent.points[1:4], 10, False, 5)
    aim, desired = car.keys.await_args.args
    assert 258. <= aim % 360. < 280. and desired <= 16.


@pytest.mark.parametrize("index, point", [(6, (.151, .288)), (8, (.145, .347)), (9, (.136, .418))])
async def test_west_descent_keeps_the_speed_cap_until_clear_of_the_maples(monkeypatch, index, point):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, 185.)
    car.speed = 16.
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="command"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    assert car.keys.await_args.args[1] <= 18.


async def test_west_overturn_stops_after_a_failed_rock_but_allows_real_motion(monkeypatch):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.131, .417), 66.)
    car.waypoint = leg, 10
    reverse = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    fail = AsyncMock(side_effect=RuntimeError("parked"))
    monkeypatch.setattr(camp_drive, "fail_parked_leg", fail)
    with pytest.raises(RuntimeError, match="parked"):
        await camp_drive.reverse_past_obstacle(car, leg.points[10], 1, 5, 1)
    assert [c.kwargs["rock"] for c in reverse.await_args_list] == [False, False, True]
    positions = iter([(.131, .417), (.131, .417), (.126, .418), (.120, .421)])
    async def moved(*args, **kwargs):
        car.position = next(positions)
    reverse.side_effect = moved
    assert await camp_drive.reverse_past_obstacle(car, leg.points[10], 1, 5, 1) == (4, 4)
    fail.assert_awaited_once()


def test_west_inner_low_entrance_stays_west_of_the_six_eight_rock():
    leg = routes.build_demo_route()[5]
    bend = leg.points[7]
    assert bend == pytest.approx((82 / 561, 192 / 561))
    rock = (.161, .355)
    assert min(routes.segment_progress(rock, a, b)["deviation"]
               for a, b in zip(leg.points[6:9], leg.points[7:9])) >= .015

    # Both the normal successful pose and the observed off-axis pose remain
    # on the route, while the next aim stays west of the obstacle.
    for point in ((.149, .334), (.152, .345)):
        assert routes.path_progress(point, leg.points[6:9])["deviation"] <= .010
        target = camp_drive.driving_target(point, leg.points, 8, .025)
        assert target[0] < point[0]


@pytest.mark.parametrize("index,point,heading,can_nudge", [
    (13, (.192997, .553376), 123.41, False),
    (10, (.136, .452), 183., True),
])
async def test_ridge_does_not_repeat_a_failed_rock_off_the_road(
        monkeypatch, index, point, heading, can_nudge):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, point, heading)
    car.waypoint = leg, index
    reverse, nudge = AsyncMock(), AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", nudge)
    monkeypatch.setattr(camp_drive, "fail_parked_leg", AsyncMock(side_effect=RuntimeError("parked")))
    with pytest.raises(RuntimeError, match="parked"):
        await camp_drive.reverse_past_obstacle(car, leg.points[index], 1, 5, 1)
    assert [c.kwargs["rock"] for c in reverse.await_args_list] == (
        [False, False, True, False] if can_nudge else [False, False, True])
    assert nudge.await_count == int(can_nudge)


@pytest.mark.parametrize("point", [(.259273324, .438230324)])
def test_parked_map_jump_rejoins_only_the_recent_road_window(point):
    leg = routes.build_demo_route()[6]
    # NAS4-8f read this stopped pose after the live frame was still near .288,.394.
    assert camp_drive.recent_route_rejoin_index(point, leg.points, 7, 7) == 5

    # The successful NAS4-5f pose is already on the current segment, so the
    # recovery branch is not entered. A genuinely distant pose remains rejected.
    assert camp_drive.recent_route_rejoin_index((.306, .376), leg.points, 7, 7) is None
    assert camp_drive.recent_route_rejoin_index((.400, .500), leg.points, 7, 7) is None


async def test_parked_map_jump_rejoins_before_declaring_the_road_lost(monkeypatch):
    leg = routes.build_demo_route()[6]
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(held=set(), release=AsyncMock())),
        last_parked_world_map=(0., (.2959, .3636), "before"),
    )
    car = camp_drive.CampCar(game, None, leg.points[6], 14.)
    calls = 0

    async def measure(*, reverse=False):
        nonlocal calls
        assert not reverse
        calls += 1
        if calls == 1:
            return "zero"
        if calls == 2:
            car.position = (.259273324, .438230324)
            return "zero"
        raise RuntimeError("rejoined")

    car.measure = measure
    async def parked_stop(*_args, **_kwargs):
        game.last_parked_world_map = (1., (.259273324, .438230324), "jumped")
        car.position = (.259273324, .438230324)

    car.wait_at_stop = parked_stop
    car.relocalize = AsyncMock()
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), 6, False, 5)
    assert car.waypoint == (leg, 5)
    car.relocalize.assert_awaited_once()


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

    async def back(parked, heading, axis, *, stop_at, seconds, rock):
        assert not rock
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


@pytest.mark.parametrize("heading,expected", [(353., [False, False]), (225., [False, False, True])])
async def test_north_hairpin_stops_reversing_a_sideways_car(monkeypatch, heading, expected):
    leg = routes.build_demo_route()[4]
    car = stalled_car()
    car.waypoint = leg, 2
    car.position, car.heading = (.563, .197), heading
    car.game.capture_evidence = AsyncMock(return_value="scene")
    car.game.last_parked_world_map = (0, None, object())
    reverse = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    with pytest.raises(camp_drive.TaskError, match="北路连续倒车无位移") as error:
        await camp_drive.back_onto_north_road(car, leg.points, 1, 2, 0, 5)
    assert [call.kwargs["rock"] for call in reverse.await_args_list] == expected
    assert error.value.details["map_pose"]["position"] == (.563, .197)
    assert error.value.details["waypoint_index"] == 2


async def test_west_row_braking_on_south_road_does_not_trigger_u_turn(monkeypatch):
    leg, south = routes.build_demo_route()[-2:]
    car = camp_drive.CampCar(SimpleNamespace(), None, leg.end, 173.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.401, .592)))
    car.keys = AsyncMock(side_effect=AssertionError("reversed the approach"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, south.points[1:4], len(leg.points)-1, False, 5)
    assert result.completed
    car.relocalize.assert_awaited_once()


def test_control_lead_tracks_speed_and_delay_and_resets_after_map():
    car = camp_drive.CampCar(None, None, (.8, .25), 90.)
    car.speed = 20.
    car.update_timing(.13, 0.)
    assert car.advance == pytest.approx(20 * camp_drive.CAMP_UNITS_PER_KMH_SECOND * .065)
    car.update_timing(.33, .05)
    assert car.advance == pytest.approx(20 * camp_drive.CAMP_UNITS_PER_KMH_SECOND * .14)
    car.speed = 40.
    car.update_timing(.18, .05)
    assert car.advance == pytest.approx(40 * camp_drive.CAMP_UNITS_PER_KMH_SECOND * .14)
    car.update_timing(1.2, .7)
    assert car.advance == .008
    car.reset_clock()
    assert car.advance == 0. and car.period == .13


@pytest.mark.parametrize(("position", "reverse_to"), [
    ((.815, .252), None),
    ((.816417, .250083), None),  # docker3
    ((.809878, .251314), None),  # docker5
    ((.830, .241), .81027),  # docker7 before reversing
    ((.815687, .239649), .80964),  # still too far east after the old fixed retreat
    ((.833, .242), .81074),
    ((.843, .242), .81074),
    ((.859, .242), .81074),
    ((.838, .260), .817),
    ((.834, .230), .807),
])
async def test_northeast_apron_keeps_turning_room_from_stopped_map(monkeypatch, position, reverse_to):
    leg = routes.build_demo_route()[8]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.805, .248), 100.)
    car.measure = AsyncMock(side_effect=["10-19", RuntimeError("next point")])
    async def stopped():
        car.position = position
    car.relocalize = stopped
    back = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="next point"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    if reverse_to is not None:
        back.assert_awaited_once_with(car, 100., axis=0, stop_at=pytest.approx(reverse_to, abs=.00001))
    else:
        back.assert_not_awaited()


async def test_northeast_apron_brakes_before_passing_the_turn(monkeypatch):
    leg = routes.build_demo_route()[8]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.804, .248), 104.)
    car.speed = 14.
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=RuntimeError("braking before turn"))
    car.keys = AsyncMock(side_effect=AssertionError("continued past apron"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="braking before turn"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)


def _camp_controls():
    held = set()
    return SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add),
                           key_up=AsyncMock(side_effect=held.remove), release=AsyncMock(side_effect=held.clear))


@pytest.mark.parametrize("period,age", [(.13, .02), (.39, .18), (.81, .68), (1.2, 1.9)])
async def test_nas_310b_apron_brakes_before_the_right_turn_carries_onto_the_bank(monkeypatch, period, age):
    leg = routes.build_demo_route()[8]
    ctl = _camp_controls()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(ocr_profile="low_cpu"),
                           camp_drive_trace=[])
    car = camp_drive.CampCar(game, None, (.842, .260), 149.)
    car.speed, car.yaw_rate = 18., 37.
    car.update_timing(period, age)
    ctl.held.update(("w", "d"))
    car.measure = AsyncMock(side_effect=["10-19", RuntimeError("next frame")])
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="next frame"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    command, = game.camp_drive_trace
    assert command["keys"] == ["Space"]
    assert command["target_kmh"] <= 10.
    assert abs(command["aim"] - camp_drive.NORTHEAST_BRIDGE_AXIS) <= 9.
    assert {call.args[0] for call in ctl.key_up.await_args_list} == {"w", "d"}


async def test_nas_310b_short_correction_expires_during_read_even_with_fast_previous_frames(monkeypatch):
    ctl = _camp_controls()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, (.842, .260), 149.)
    car.waypoint = routes.build_demo_route()[8], 2
    car.speed = 11.
    await car.keys(163., 10.)
    assert ctl.held == {"d"}
    deadline = car.turn_until
    assert 0. < deadline - car.previous <= .32
    # An uninterrupted sequence of fresh reads must not renew the lock.
    await car.keys(165., 10.)
    assert car.turn_until == deadline
    released = asyncio.Event()

    def release():
        ctl.held.clear()
        released.set()

    async def sample(*_):
        await asyncio.wait_for(released.wait(), timeout=.6)
        return "fresh", False

    ctl.release.side_effect = release
    monkeypatch.setattr(camp_drive, "driving_sample", sample)
    assert await car.driving_feedback() == ("fresh", False)
    assert not ctl.held and car.turn_limits == 1
    await car.keys(163., 10.)
    assert not ctl.held


@pytest.mark.parametrize("leg_index", list(range(1, 18)))
async def test_all_camp_legs_release_inputs_on_late_feedback(monkeypatch, leg_index):
    ctl = _camp_controls()
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl),
                                            ctx=SimpleNamespace(log=Mock())), None, (.5, .5), 0.)
    car.waypoint = routes.build_demo_route()[leg_index - 1], 2
    car.previous -= .8
    ctl.held.update(("a", "w"))
    monkeypatch.setattr(camp_drive, "driving_sample", AsyncMock(return_value=("fresh", False)))
    assert await car.driving_feedback() == ("fresh", False)
    assert not ctl.held and car.slow_until > car.straight_until
    await car.keys(40., 15.)
    assert not ctl.held


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("number,index,point,heading,speed,aim,desired,key", [
    (9, 3, (.86038, .30775), 155.4, 2., 163.6, 12., "d"),
    (17, 14, (.54253, .63193), 19.9, 8., 5.2, 28., "a"),
    (17, 15, (.54335, .62801), 8.7, 6., 3.5, 28., "a"),
])
async def test_climb_keeps_throttle_through_a_trim_only_with_fresh_feedback(
        monkeypatch, late, number, index, point, heading, speed, aim, desired, key):
    ctl = _camp_controls()
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, point, heading)
    car.waypoint = routes.build_demo_route()[number-1], index
    car.speed = speed
    await car.keys(aim, desired)
    assert ctl.held == {key, "w"}
    car.turn_until = car.previous - .01
    if late:
        car.previous -= .30
    trimmed, released = asyncio.Event(), asyncio.Event()

    def trim(key):
        ctl.held.remove(key)
        trimmed.set()

    def release():
        ctl.held.clear()
        released.set()

    async def sample(*_):
        await asyncio.wait_for(trimmed.wait(), .3)
        assert ctl.held == {"w"}
        if late:
            await asyncio.wait_for(released.wait(), .5)
        return "fresh", False

    ctl.key_up.side_effect = trim
    ctl.release.side_effect = release
    monkeypatch.setattr(camp_drive, "driving_sample", sample)
    assert await car.driving_feedback() == ("fresh", False)
    await car.keys(aim, desired)
    assert ctl.held == (set() if late else {"w"})
    assert ctl.release.await_count == int(late)


@pytest.mark.parametrize("yaw_rate,keep", [(-32.15, True), (32.15, False), (0., False)])
async def test_slab_entry_only_keeps_power_as_the_wheels_straighten(yaw_rate, keep):
    ctl = _camp_controls()
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None,
                             (.539636, .634952), 33.39)
    car.waypoint = routes.build_demo_route()[-1], 14
    car.speed, car.yaw_rate, car.straight_until = 9., yaw_rate, car.previous + 1.
    ctl.held.update(("a", "w"))
    await car.keys(3., 12.)
    assert ctl.held == ({"w"} if keep else set())


@pytest.mark.parametrize("point,heading,speed", [
    ((.543, .628), 25., 8.), ((.553, .621), 358., 9.),
    ((.550, .626), 19., 7.), ((.541, .623), 0., 18.),
    (routes.CAMP_SOUTH_RAMP_CREST, 2., 5.),
])
async def test_climb_releases_throttle_at_edges_speed_and_crest(point, heading, speed):
    ctl = _camp_controls()
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, point, heading)
    car.waypoint = routes.build_demo_route()[-1], 15
    car.speed, car.straight_until = speed, car.previous + 1.
    ctl.held.update(("a", "w"))
    await car.keys(0., 28.)
    assert not ctl.held


async def test_nas_310b_recheck_misaligned_apron_before_accelerating_and_reject_off_deck(monkeypatch):
    leg = routes.build_demo_route()[8]
    point = (.848, .292)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=_camp_controls()),
                           patrol_map_relocalizations=0, last_parked_world_map=(0., 0., "map"),
                           capture_evidence=AsyncMock(return_value="evidence"))
    car = camp_drive.CampCar(game, None, point, 201.)
    car.speed = 26.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=AssertionError("unsafe throttle before the parked map"))
    reverse = AsyncMock()
    monkeypatch.setattr(camp_drive, "adjust_on_bridge", reverse)
    monkeypatch.setattr(camp_drive, "_brake_to_rest",
                        AsyncMock(return_value=np.zeros((1080, 1920, 3), np.uint8)))
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=((.84001448, .32819373), 180.)))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(camp_drive.TaskError) as error:
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    assert error.value.code == "overworld_v2_bridge_off_deck"
    assert error.value.details["map_pose"]["heading"] == 180.
    reverse.assert_not_awaited()
    assert not camp_drive.bridge_adjustment(car.position, car.heading, entrance=True)


async def test_northeast_still_on_apron_allows_short_reverse_then_requires_new_fix(monkeypatch):
    leg = routes.build_demo_route()[8]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=_camp_controls()),
                           patrol_map_relocalizations=0, last_parked_world_map=(0., 0., "map"),
                           camp_waits=[], capture_evidence=AsyncMock(return_value="evidence"))
    car = camp_drive.CampCar(game, None, (.848, .292), 201.)
    car.measure = AsyncMock(side_effect=["zero", RuntimeError("crossing")])
    car.keys = AsyncMock()
    reverse = AsyncMock()
    monkeypatch.setattr(camp_drive, "adjust_on_bridge", reverse)
    monkeypatch.setattr(camp_drive, "_brake_to_rest",
                        AsyncMock(return_value=np.zeros((1080, 1920, 3), np.uint8)))
    parked = AsyncMock(side_effect=[((.854, .308), 192.), ((.851, .302), 154.)])
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", parked)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="crossing"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    reverse.assert_awaited_once()
    gear, aim, travel = reverse.await_args.args[1]
    assert gear and aim == camp_drive.NORTHEAST_BRIDGE_AXIS and 0. < travel <= .012
    assert parked.await_count == 2
    assert [w["map_pose"]["heading"] for w in game.camp_waits] == [154.]
    assert car.waypoint == (leg, 3)


@pytest.mark.parametrize("cleared", [True, False])
async def test_docker7_east_apron_crawl_requires_a_new_on_lane_map(monkeypatch, cleared):
    leg = routes.build_demo_route()[8]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=_camp_controls()),
                           patrol_map_relocalizations=0, last_parked_world_map=(0., 0., "map"),
                           camp_waits=[], capture_evidence=AsyncMock(return_value="evidence"))
    # Reproduce the early stop just after docker7's last logged command,
    # then return the measured world-map pose and simulate the correction.
    car = camp_drive.CampCar(game, None, (.853, .280), 154.)
    shoulder = ((.85458004, .28491090), 153.435)
    assert not camp_drive.northeast_parked_on_lane(*shoulder)
    after = ((.8585, .296), 168.) if cleared else ((.8614, .2993), 166.)
    parked = AsyncMock(side_effect=[shoulder, after])
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", parked)
    monkeypatch.setattr(camp_drive, "_brake_to_rest",
                        AsyncMock(return_value=np.zeros((1080, 1920, 3), np.uint8)))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    samples = iter([((.8552, .2863), 155.), ((.8565, .2905), 162.), after])
    async def measure(*, reverse):
        if car.waypoint[1] == 3:
            raise RuntimeError("crossing")
        assert not reverse
        if parked.await_count:
            car.position, car.observed_heading = next(samples)
        return "1-9"
    car.measure = measure
    car.keys = AsyncMock()
    if cleared:
        with pytest.raises(RuntimeError, match="crossing"):
            await camp_drive.drive_leg(car, leg, (), 2, False, 5)
        assert [w["map_pose"]["heading"] for w in game.camp_waits] == [168.]
    else:
        with pytest.raises(camp_drive.TaskError) as error:
            await camp_drive.drive_leg(car, leg, (), 2, False, 5)
        assert error.value.code == "overworld_v2_bridge_off_deck"
        assert not game.camp_waits
    assert parked.await_count == 2
    assert car.keys.await_count == 3
    for command in car.keys.await_args_list:
        assert command.args == (pytest.approx(172.94, abs=.01), 7.)
        assert command.kwargs == {"reverse": False}


@pytest.mark.parametrize(("point", "heading"), [
    ((.85458, .28491), 140.),  # outward
    ((.8565, .284), 149.5),   # nose projected past the margin before steering engages
    ((.858, .293), 165.),     # insufficient room before the rail
    ((.862, .296), 154.),     # already level with the rail
    ((.875012, .273660), 140.),  # source1
    ((.840014, .328194), 180.),  # NAS, beyond the west rail
])
def test_docker7_never_drive_across_rail_or_away_from_apron(point, heading):
    assert not camp_drive.northeast_parked_on_lane(point, heading)
    assert camp_drive.bridge_adjustment(point, heading, entrance=True) is None


@pytest.mark.parametrize(("leg_number", "index", "position", "heading"), [
    (14, 3, (.604, .509), 322.),
    (17, 4, (.436, .649), 140.),
    (17, 5, (.448, .666), 103.),
    (17, 6, (.465, .663), 94.),
    (17, 7, (.471, .656), 45.),
])
async def test_circuit_turn_entries(monkeypatch, leg_number, index, position, heading):
    leg = routes.build_demo_route()[leg_number - 1]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, position, heading)
    car.relocalize = AsyncMock()
    car.speed = 12.
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    aim, desired = car.keys.await_args.args
    if leg_number == 14:
        assert 0. < aim < 16.
        assert desired <= 21.
    else:
        if index == 4:
            car.relocalize.assert_awaited_once()
            assert 90. < aim < 135.
        elif index == 7:
            # Leave the brick corner, without cutting towards the left rubble.
            assert 67. <= aim < 70. and desired <= 15.
        else:
            assert aim == pytest.approx(45.)
        assert desired <= 20.


@pytest.mark.parametrize(("index", "estimated", "actual"), [
    (3, (.547, .184), (.559, .193)),  # before the north road trees
    (6, (.442, .191), (.433, .191)),  # resume farther along the road
])
async def test_north_return_uses_a_stopped_fix_before_the_bend(monkeypatch, index, estimated, actual):
    leg = routes.build_demo_route()[4]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, estimated, 267.)
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))

    async def stopped_map():
        car.position, car.heading = actual, 271.

    car.relocalize = AsyncMock(side_effect=stopped_map)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.keys.await_args.kwargs["reverse"] is False
    if index == 6:
        assert car.keys.await_args.args[1] <= 22.
    else:
        assert car.keys.await_args.args[0] % 360 > 270.
        assert car.keys.await_args.args[1] == 16.


def test_north_bend_clears_the_mound_on_the_northern_branch():
    road = routes.build_demo_route()[4].points[2:6]
    for x, y in ((.500, .207), (.5019, .2153)):
        nearest = routes.path_progress((x, y), road)
        assert nearest["deviation"] >= .018
    assert all(y < .2 for _, y in road)


def stalled_car():
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=Mock()),
                           site=SimpleNamespace(raise_service_error=AsyncMock(), video_status=AsyncMock()),
                           frame=AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))),
                           texts=AsyncMock(return_value=[]), patrol_map_relocalizations=0)
    car = camp_drive.CampCar(game, SimpleNamespace(capture=AsyncMock(return_value=None)), (.467, .716), 8.)
    car.previous -= 3.
    return car


def video_progress(n, dropped=0):
    return {"frames": n, "dropped_frames": dropped, "current_time": n/30, "paused": False}


async def test_video_gap_releases_then_reanchors_after_live_driver_frame(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import vehicle_control

    car = stalled_car()
    car.speed = 25.
    game = car.game
    game.site.video_status.side_effect = [video_progress(10), video_progress(10), video_progress(11, 1),
                                           video_progress(14), video_progress(20)]
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(vehicle_control, "police_driver_meter", Mock(side_effect=[False, True]))
    brake = AsyncMock()
    fix = AsyncMock(return_value=((.470, .710), 16.))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", fix)

    async def check_stopped():
        game.browser.input.release.assert_awaited()
        brake.assert_not_awaited()

    game.site.raise_service_error.side_effect = check_stopped
    assert await car.measure() is None
    assert game.frame.await_count == 2 and game.patrol_map_relocalizations == 1
    brake.assert_awaited_once_with(game, "Space")
    fix.assert_awaited_once_with(game)
    assert car.position == (.470, .710) and car.heading == 16. and car.speed == 0.


async def test_video_gap_times_out_without_game_input(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import vehicle_control

    car = stalled_car()
    car.source.capture.side_effect = camp_drive.TaskError("no_video", "lost")
    car.game.site.video_status.return_value = video_progress(10)
    monkeypatch.setattr(vehicle_control, "DRIVE_VIDEO_WAIT_SECONDS", .01)
    with pytest.raises(camp_drive.TaskError) as failure:
        await car.measure()
    assert failure.value.code == "no_video" and failure.value.details["position"] == car.position
    car.game.browser.input.release.assert_awaited_once()
    car.game.browser.input.key_down.assert_not_awaited()
    assert car.game.patrol_map_relocalizations == 0


async def test_video_recovery_stops_at_forced_logout(monkeypatch):
    car = stalled_car()
    car.game.site.video_status.side_effect = [video_progress(1), video_progress(5)]
    car.game.texts.return_value = [TextHit("账号已在其他设备登录，此客户端被强制下线", .99, .5, .5, .32, .03)]
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(camp_drive.TaskError) as failure:
        await car.measure()
    assert failure.value.code == "account_in_use"
    car.game.browser.input.key_down.assert_not_awaited()
    assert car.game.patrol_map_relocalizations == 0


@pytest.mark.parametrize("source, delay", [
    ("meter", 1.), ("meter", 4.5), ("meter", 8.), ("video", 8.), ("dropped", 4.5), ("stalled", 4.5),
])
async def test_stationary_progress_clock_excludes_only_completed_relocalization(monkeypatch, source, delay):
    leg = routes.build_demo_route()[0]
    car = stalled_car()
    car.position, car.heading = leg.start, 340.
    now = 100.

    async def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", advance)
    car.reset_clock()
    car.last_hud -= 2.1
    ctl = car.game.browser.input
    ctl.held = set()
    ctl.key_down.side_effect = ctl.held.add
    ctl.release.side_effect = ctl.held.clear
    tiles = {name: np.zeros((h, w, 3), np.uint8)
             for name, (_, _, w, h) in [("map", camp_drive.MINIMAP), ("speed", camp_drive.METER)]}
    sample = SimpleNamespace(tile=tiles.get)
    recovering = source in ("video", "meter")
    delayed = False

    async def observe(*_):
        nonlocal delayed
        if "w" in ctl.held and not delayed:
            if recovering:
                raise RuntimeError("forward")
            delayed = True
            await advance(delay)
            if source == "dropped":
                return None, False
        return sample, source == "video" and not car.game.patrol_map_relocalizations

    async def stopped_fix(_):
        await advance(delay)
        return leg.start, 340.

    monkeypatch.setattr(camp_drive, "driving_sample", observe)
    bands = (["unknown"] if source == "meter" else []) + ["zero"] * 3
    monkeypatch.setattr(camp_drive, "cruiser_speed_band", Mock(side_effect=bands))
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: None)
    monkeypatch.setattr(camp_drive, "police_driver_meter", lambda *_: False)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", stopped_fix)
    monkeypatch.setattr(camp_drive, "reverse_past_obstacle", AsyncMock(side_effect=RuntimeError("blocked")))
    with pytest.raises(RuntimeError, match="forward" if recovering else "blocked"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    assert car.game.patrol_map_relocalizations == 1
    ctl.key_down.assert_any_await("w")


@pytest.mark.parametrize("prior_travel", [0., .220])
async def test_stationary_minimap_drift_does_not_extend_throttle_at_north_platform(monkeypatch, prior_travel):
    # 573c8885, immediately after 4.12. The wheels were pinned at zero
    # while repeated minimap fixes pulled x from .496 towards .521.
    leg = routes.build_demo_route()[3]
    car = stalled_car()
    car.position, car.heading = (.496, .089), 92.
    now = 100.

    async def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", advance)
    car.reset_clock()
    car.travel = prior_travel
    ctl = car.game.browser.input
    ctl.held = set()
    ctl.key_down.side_effect = ctl.held.add
    tiles = {name: np.zeros((h, w, 3), np.uint8)
             for name, (_, _, w, h) in [("map", camp_drive.MINIMAP), ("speed", camp_drive.METER)]}
    monkeypatch.setattr(camp_drive, "driving_sample", AsyncMock(return_value=(SimpleNamespace(tile=tiles.get), False)))
    monkeypatch.setattr(camp_drive, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 0)
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", lambda *_args, **_kwargs: (.521, .091))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(side_effect=RuntimeError("stopped")))
    with pytest.raises(RuntimeError, match="stopped"):
        await camp_drive.drive_leg(car, leg, (), 13, False, 5)
    ctl.key_down.assert_any_await("w")
    assert car.travel == prior_travel
    if prior_travel:
        assert car.position[0] > .510  # normal road matching has resumed
    else:
        assert car.position == (.496, .089)  # 4.12 now has a stopped fix
    assert 3.8 < now - 100. <= 3.8 + camp_drive.CONTROL_PERIOD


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


def test_existing_driver_can_confirm_both_braking_hotkeys_without_obscured_exit():
    hits = [TextHit(label, .96, .95, y, .06, .02) for label, y in
            (("切换视角", .56), ("刹车 SPACE", .63), ("手刹 LShift", .66))]
    assert camp_drive.camp_driver_controls(hits)
    for missing in range(3):
        assert not camp_drive.camp_driver_controls(hits[:missing] + hits[missing+1:])
    assert not camp_drive.camp_driver_controls([TextHit(h.text, h.score, .5, h.y, .1, .02) for h in hits])


@pytest.mark.parametrize("digits_visible", [True, False])
async def test_obscured_meter_reanchors_once_from_fresh_digits_or_driver_controls(digits_visible):
    labels = [TextHit(s, .99, .9, .7, .06, .02) for s in ("下车", "刹车")]
    pixels = np.zeros((1080,1920,3), np.uint8)
    if digits_visible:
        x,y,w,h = camp_drive.METER
        pixels[y:y+h,x:x+w] = load_template(
            Path(__file__).parent / "fixtures/overworld_v2/camp_foliage_meter.png"
        )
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


@pytest.mark.parametrize("leg_index, waypoint, position, heading, min_aim, max_aim, max_speed", [
    (13, 11, (.561, .643), 83., 40., 82., 19.),
    (17, 5, (.453, .644), 65., 75., 98., 20.),
    (17, 9, (.510, .640), 95., 89., 91., 17.),
    (17, 9, (.514, .643), 97., 78., 94., 17.),
    (17, 10, (.516, .643), 53., 78., 94., 17.),
    (17, 10, (.520, .652), 72., 75., 85., 15.),
    (17, 13, (.533, .645), 47., 21., 27., 15.),
    (17, 14, (.5406, .6367), 26., 5., 10., 15.),
    (17, 10, (.535, .619), 51., -1., 15., 23.),
])
async def test_bay_approach_and_south_bend_prepare_before_outer_verge(
        monkeypatch, leg_index, waypoint, position, heading, min_aim, max_aim, max_speed):
    leg = routes.build_demo_route()[leg_index - 1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.speed = 20.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), waypoint, False, 5)
    aim, desired = car.keys.await_args.args
    assert min_aim < aim < max_aim and desired <= max_speed


@pytest.mark.parametrize("stopped", [(.401, .588), (.406, .584)])
async def test_segmented_ramp_turn_does_not_chase_a_marker_behind_the_car(monkeypatch, stopped):
    leg = routes.build_demo_route()[15]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.396, .570), 188.)
    car.measure = AsyncMock(return_value="1-9")
    car.keys = AsyncMock(side_effect=AssertionError("already on the south road"))
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", stopped))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), len(leg.points) - 1, True, 5)
    assert result.completed and result.position == stopped


@pytest.mark.parametrize(("number", "index", "estimate", "measured"), [
    (4, 5, (.104, .195), (.114, .181)),
    (7, 6, (.299, .374), (.311, .379)),
    (7, 13, (.575, .277), (.571, .285)),
    (13, 2, (.459, .723), (.467, .735)),
    (14, 2, (.604, .564), (.617, .561)),
])
async def test_reanchor_before_narrow_bends_during_existing_pause(monkeypatch, number, index, estimate, measured):
    leg = routes.build_demo_route()[number-1]
    parked = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, parked),
                           capture_evidence=AsyncMock(side_effect=lambda label, **_: label))
    car = camp_drive.CampCar(game, None, estimate, 12.)
    now = 100.

    async def tick(dt):
        nonlocal now
        now += dt

    async def fix(_):
        await tick(4.)
        return measured, 11.

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, time_ns=lambda: 1))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", fix)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=parked))
    await car.wait_at_stop(leg, index)
    stop, = game.camp_waits
    assert stop["stationary_seconds"] == 6. and now == 106.
    assert stop["map_pose"]["position"] == car.position == measured
    assert car.last_road == car.previous == now
    assert game.patrol_map_relocalizations == 1


@pytest.mark.parametrize("index, position, heading, by_drums", [
    (6, (.114, .181), 11., True),
    (7, (.116, .171), 16., True),
    (6, (.103, .187), 9., False),   # left of center, by the crates
    (7, (.118, .158), 48., False),  # already clear
])
async def test_north_road_clears_the_right_drums_before_turning(monkeypatch, index, position, heading, by_drums):
    leg = routes.build_demo_route()[3]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    aim, speed = car.keys.await_args.args
    if by_drums:
        assert -16. <= aim < 0. and speed <= 15.
    else:
        assert aim > 25.


def test_west_row_leaves_room_for_the_pole_before_returning_to_the_lane():
    row = routes.build_demo_route()[15]
    assert row.end == routes.CAMP_RAMP_TURN
    assert row.points[1] == routes.CAMP_NORTHWEST_EXIT
    # Two southbound recordings stopped with the nose on this pole.
    assert routes.path_progress((.404, .449), row.points)["deviation"] > .013
    assert all(.38 < x < .40 for x, y in row.points if .430 <= y <= .520)


@pytest.mark.parametrize("index,point,heading,low,high", [
    (6, (.374, .475), 151., 163., 165.),
    (7, (.391, .485), 136., 180., 185.),
    (8, (.402, .500), 147., 195., 202.),
])
async def test_west_fence_avoids_cutting_across_the_dirt_track(monkeypatch, index, point, heading, low, high):
    leg = routes.build_demo_route()[15]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    aim, speed = car.keys.await_args.args
    assert low <= aim <= high and speed <= 14.
    assert car.guarded_steering()


async def test_warehouse_reanchors_before_the_bend(monkeypatch):
    leg = routes.build_demo_route()[15]
    car = camp_drive.CampCar(SimpleNamespace(), None, leg.points[3], 229.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.411, .422)))
    car.keys = AsyncMock(side_effect=RuntimeError("bend"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="bend"):
        await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 4)


async def test_warehouse_crosses_16_7_without_chasing_a_guide_behind_the_car(monkeypatch):
    leg = routes.build_demo_route()[15]
    car = camp_drive.CampCar(None, None, (.38405, .49689), 167.)
    car.waypoint = leg, 7
    car.travel, car.speed, car.previous = .08, 16., 99.86
    tiles = {key: np.zeros((h, w, 3), np.uint8)
             for key, (_, _, w, h) in (("map", camp_drive.MINIMAP), ("speed", camp_drive.METER))}
    car.driving_feedback = AsyncMock(return_value=(SimpleNamespace(tile=tiles.get), False))
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: 100.))
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 16)
    monkeypatch.setattr(camp_drive, "arrow", lambda *a, **k: 167.)
    # Consecutive measured samples. The match moved x west even as the
    # vehicle was travelling southeast. Keep the original .008 radius.
    guides = leg.points[6:9]
    assert not camp_drive.passed_bend(car.position, *guides, .008)
    assert not camp_drive.passed_bend((.38212, .50014), *guides, .008)
    await car.measure()
    assert car.position[0] > .38405
    assert camp_drive.passed_bend(car.position, *guides, .008)


@pytest.mark.parametrize("cleared", [False, True])
async def test_west_fence_rechecks_clearance_before_resuming_after_rubble(monkeypatch, cleared):
    leg = routes.build_demo_route()[15]
    start = (.419, .529)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), capture_evidence=AsyncMock(return_value="blocked.png"),
                           last_parked_world_map=(0, None, object()))
    car = camp_drive.CampCar(game, None, start, 176.)
    car.keys = AsyncMock(side_effect=AssertionError("no forward drive without a new stopped position"))
    clock = 0.

    async def tick(_):
        nonlocal clock
        clock += 4.

    async def measure(*, reverse):
        if car.position != start:
            assert car.waypoint == (leg, 7)
            raise RuntimeError("rejoined")
        return "zero"

    async def back(car, aim, axis, *, stop_at, seconds, rock):
        assert axis == 1 and .493 <= stop_at <= .495
        if cleared and rock:
            car.position = (.401, .490)

    car.measure, car.relocalize = measure, AsyncMock()
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: clock, time_ns=lambda: 1))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    retreat = AsyncMock(side_effect=back)
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    expected = RuntimeError if cleared else camp_drive.TaskError
    with pytest.raises(expected, match="rejoined" if cleared else "停车地图未确认退够转向距离"):
        await camp_drive.drive_leg(car, leg, (), 9, False, 3)
    assert retreat.await_count == 3
    assert retreat.await_args_list[0].args[1] == 176.
    assert retreat.await_args_list[2].kwargs["rock"]


@pytest.mark.parametrize("index, position, heading, desired_index, low, high", [
    (4, (.419, .632), 136., 4, 130., 139.),  # hold the outside arc past the barrels
    (4, (.453, .646), 106., 5, 65., 85.),   # clear of the rock, face away from the wall
    (10, (.519, .643), 97., 10, 59., 80.),  # start turning before the ramp fence
])
async def test_south_approach_uses_the_open_side_of_each_bend(
        monkeypatch, index, position, heading, desired_index, low, high):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.speed = 20.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    assert car.waypoint == (leg, desired_index)
    aim, speed = car.keys.await_args.args
    assert low <= aim <= high
    assert speed <= 20.


async def test_south_road_looks_past_outer_marker_before_brick_corner(monkeypatch):
    leg = routes.build_demo_route()[-1]
    index = leg.points.index(routes.CAMP_SOUTH_ROCK_OUTSIDE)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.425, .636), 125.)
    car.speed = 22.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, True, 5)
    # Steering right to 145° here put the car on the brick corner at (.493,.665).
    assert 115. <= car.keys.await_args.args[0] <= 130.


@pytest.mark.parametrize(("point", "heading", "minimum", "maximum"), [
    ((.444, .651), 110., 78., 85.),
    ((.453, .651), 81., 78., 87.),
    ((.460, .651), 62., 78., 87.),
    ((.465, .647), 49., 90., 98.),
    ((.481, .645), 57., 86., 98.),
])
async def test_south_rubble_holds_east_through_the_gap(monkeypatch, point, heading, minimum, maximum):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.speed = 20.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("steered"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steered"):
        await camp_drive.drive_leg(car, leg, (), 5, True, 5)
    aim, speed = car.keys.await_args.args
    assert minimum <= aim <= maximum and speed <= 15.


async def test_south_rubble_uses_one_stopped_fix_before_turning(monkeypatch):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.442, .651), 111.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.449, .655)))
    car.keys = AsyncMock(side_effect=RuntimeError("steered"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steered"):
        await camp_drive.drive_leg(car, leg, (), 4, True, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 5)
    assert 70. <= car.keys.await_args.args[0] <= 78.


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


async def test_east_of_rock_does_not_turn_back_to_the_brick_wall(monkeypatch):
    leg = routes.build_demo_route()[-1]
    index = leg.points.index(routes.CAMP_SOUTH_ROCK_EXIT)
    car = camp_drive.CampCar(SimpleNamespace(), None, (.479, .639), 79.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), index, True, 5)
    assert car.waypoint[1] > index
    assert 75. <= car.keys.await_args.args[0] <= 105.


@pytest.mark.parametrize("position, heading, next_index, max_aim", [
    ((.478, .639), 60., 7, 99.),
    ((.497, .638), 103., 8, 99.),
    ((.527, .644), 97., 12, 65.),
    ((.539, .647), 75., 13, 10.),
])
async def test_south_dirt_lane_advances_past_missed_guides_before_ramp(
        monkeypatch, position, heading, next_index, max_aim):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="command"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_SOUTH_RAMP_BEND[0]), True, 5)
    assert car.waypoint == (leg, next_index)
    assert abs(car.keys.await_args.args[0]) <= max_aim


@pytest.mark.parametrize("point", [(.493, .665), (.5714, .6458), (.480, .620)])
def test_south_dirt_lane_cannot_credit_wall_overshoot_or_platform(point):
    points = routes.build_demo_route()[-1].points
    index = points.index(routes.CAMP_SOUTH_RAMP_BEND[0])
    assert not camp_drive.passed_bend(point, *points[index-1:index+2], .008)


async def test_blocked_rock_lengthens_reverse_until_stopped_map_shows_clearance(monkeypatch):
    car = SimpleNamespace(position=(.454, .645), heading=133., game=SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)))
    samples = iter([(.453, .644), (.452, .644), (.428, .620)])

    async def reverse(_car, nose, axis, *, stop_at, seconds, rock):
        assert not rock
        assert axis == 0 and nose == 133. and stop_at < car.position[0]
        car.position = next(samples)

    drive = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive, "back_to_clearance", drive)
    used, strikes = await camp_drive.reverse_past_obstacle(car, (.479, .654), 1, 5, 1, south_rock=True)
    assert (used, strikes) == (3, 3)
    assert [call.kwargs["seconds"] for call in drive.await_args_list] == [1.6, 2.5, 3.5]


@pytest.mark.parametrize(("position", "heading", "expected_target"), [
    ((.444, .651), 116., routes.CAMP_SOUTH_ROCK_EXIT),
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
    assert 45. <= aim <= 90. and speed <= 20.


async def test_reverse_that_clears_first_time_stops_at_short_clearance(monkeypatch):
    car = SimpleNamespace(position=(.4, .6), heading=90., game=SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)))
    tap = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", (.387, .6)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", tap)
    assert await camp_drive.reverse_past_obstacle(car, (.45, .6), 1, 5, 1) == (1, 1)
    tap.assert_awaited_once_with(car, 90., 0, stop_at=.39, seconds=1.6, rock=False)


async def test_northeast_zero_reverse_rejoins_measured_staging_after_direction_change(monkeypatch):
    leg = routes.build_demo_route()[13]
    index = leg.points.index((.603, .430))
    frame = np.zeros((1080, 1920, 3), np.uint8)
    control = SimpleNamespace(held=set(), release=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()),
                           browser=SimpleNamespace(input=control),
                           last_parked_world_map=(0, None, frame),
                           capture_evidence=AsyncMock(return_value="scene"))
    car = camp_drive.CampCar(game, None, (.6173, .4315), 329.)
    car.waypoint = (leg, index)
    car.relocalize = AsyncMock()

    async def pinned_reverse(*_args, **_kwargs):
        # The old recovery repeats this same no-displacement map pose.
        return None

    async def forward_to_staging(_car, aim, *, travel, seconds):
        assert not (travel <= 0 or seconds <= 0)
        assert 0. <= aim <= 360.
        car.position = leg.points[5]
        car.heading = 4.

    monkeypatch.setattr(camp_drive, "back_to_clearance", pinned_reverse)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", forward_to_staging)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())

    used, strikes = await camp_drive.reverse_past_obstacle(
        car, leg.points[index], 0, 5, 1)

    assert (used, strikes) == (2, 3)
    assert car._camp_route_rejoin_index == 6
    assert car.position == leg.points[5]
    assert control.release.await_count == 1
    assert any("零速无位移" in call.args[0] for call in game.ctx.log.call_args_list)


async def test_northeast_zero_reverse_stops_after_bounded_direction_change(monkeypatch):
    leg = routes.build_demo_route()[13]
    index = leg.points.index((.603, .430))
    frame = np.zeros((1080, 1920, 3), np.uint8)
    control = SimpleNamespace(held=set(), release=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()),
                           browser=SimpleNamespace(input=control),
                           last_parked_world_map=(0, None, frame),
                           capture_evidence=AsyncMock(return_value="scene"))
    car = camp_drive.CampCar(game, None, (.6173, .4315), 329.)
    car.waypoint = (leg, index)
    monkeypatch.setattr(camp_drive, "back_to_clearance", AsyncMock())
    forward = AsyncMock()
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", forward)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())

    with pytest.raises(camp_drive.TaskError, match="零速调位未确认"):
        await camp_drive.reverse_past_obstacle(car, leg.points[index], 0, 5, 1)

    assert forward.await_count == 2
    assert control.release.await_count == 1
    assert game.capture_evidence.await_count == 2


def test_southwest_handoff_requires_the_endpoint_to_remain_on_its_route_axis():
    leg = routes.build_demo_route()[0]
    following = routes.build_demo_route()[1].points[1]
    start, end = leg.points[-2:]

    assert camp_drive.passed_bend(
        (.32390, .75148), start, end, following, .021, axis_radius=.010)
    assert not camp_drive.passed_bend(
        (.32164, .73457), start, end, following, .021, axis_radius=.010)


async def test_off_axis_handoff_can_move_forward_back_to_the_route_axis(monkeypatch):
    leg = routes.build_demo_route()[0]
    ctl = SimpleNamespace(held=set(), release=AsyncMock(), key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl))
    car = camp_drive.CampCar(game, None, (.32164, .73457), 293.)
    moved = False

    async def measure(*, reverse=False):
        nonlocal moved
        assert not reverse
        if not moved:
            moved = True
            car.position = (.3140, .7485)
        return "zero"

    car.measure = measure
    car.relocalize = AsyncMock()
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())

    assert await camp_drive.rejoin_route_axis_after_map_fix(car, leg, .010)
    assert moved and routes.path_progress(car.position, leg.points)["deviation"] <= .010
    assert car.relocalize.await_count == 1
    assert ctl.release.await_count == 1


async def test_off_axis_handoff_is_rejoined_before_the_next_leg_starts(monkeypatch):
    leg = routes.build_demo_route()[0]
    held = set()
    ctl = SimpleNamespace(held=held, release=AsyncMock(side_effect=held.clear),
                          key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.discard))
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0)
    car = camp_drive.CampCar(game, None, (.376, .778), 297.)
    now = 0.
    relocations = 0
    moved = False

    async def tick(seconds):
        nonlocal now
        now += seconds

    async def measure(*, reverse=False):
        nonlocal moved
        assert not reverse
        if relocations >= 1 and not moved:
            moved = True
            car.position = (.314, .7485)
        return "zero"

    async def relocalize():
        nonlocal relocations
        relocations += 1
        if relocations == 1:
            car.position, car.heading = (.32164, .73457), 293.
        car.reset_clock()

    car.measure = measure
    car.relocalize = relocalize
    car.previous = now
    monkeypatch.setattr(camp_drive.time, "monotonic", lambda: now)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())

    result = await camp_drive.drive_leg(car, leg, routes.build_demo_route()[1].points[1:4], 9, False, 5)
    assert result.completed and moved and relocations == 2
    assert any(call.args == ("w",) for call in ctl.key_down.await_args_list)


async def test_off_axis_handoff_leaves_a_normal_route_pose_untouched(monkeypatch):
    leg = routes.build_demo_route()[0]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None,
                             (.32390, .75148), 300.)
    car.keys = AsyncMock(side_effect=AssertionError("normal handoff moved"))
    assert not await camp_drive.rejoin_route_axis_after_map_fix(car, leg, .010)


async def test_off_axis_handoff_refuses_a_pose_without_a_safe_route_projection(monkeypatch):
    leg = routes.build_demo_route()[0]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None,
                             (.350, .700), 293.)
    car.keys = AsyncMock(side_effect=AssertionError("unsafe handoff moved"))
    assert not await camp_drive.rejoin_route_axis_after_map_fix(car, leg, .010)


@pytest.mark.parametrize(("point", "heading", "speed", "wide"), [
    ((.615, .458), 11., 18., True),   # NAS4, stopped on the outside grass
    ((.613, .453), 11., 15., True),   # Local17, same stopped map
    ((.615, .458), 345., 18., True),  # hold the arc instead of chasing the outer guide
    ((.613, .458), 1., 14., True),    # the old target steered right towards x=.620
    ((.619, .455), 3., 19., True),
    ((.611, .458), 8., 17., False),   # still inside the line at the rubble
    ((.610, .471), 3., 18., False),   # still clearing rubble on the left
])
async def test_northeast_turn_starts_after_clearing_inner_rubble(monkeypatch, point, heading, speed, wide):
    leg = routes.build_demo_route()[13]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.speed = speed
    car.update_timing(.14, .012)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), 5, False, 5)
    aim, desired = car.keys.await_args.args
    original = routes.bearing_deg(point, camp_drive.driving_target(point, leg.points[:-1], 5, .017 + car.advance))
    if wide:
        assert -25. <= aim <= -10. and aim < original
    elif point[1] <= .460:
        assert 10. < aim <= original
    else:
        assert aim == pytest.approx(original)
    assert desired == 15. and not car.keys.await_args.kwargs["reverse"]


async def test_red_wall_rechecks_at_the_narrow_gap_only_once(monkeypatch):
    leg = routes.build_demo_route()[13]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.611, .503), 4.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.619, .494)))
    car.keys = AsyncMock(side_effect=RuntimeError("steered"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steered"):
        await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint[1] == 4 and car.keys.await_args.args[0] < -8.


@pytest.mark.parametrize(("number", "waypoint"), [(4, 6), (4, 7), (6, 2), (6, 3), (14, 3), (14, 4), (14, 5), (14, 6), (14, 7)])
async def test_parked_approach_does_not_snap_the_vehicle_onto_the_road(monkeypatch, number, waypoint):
    _, _, w, h = camp_drive.METER
    _, _, mw, mh = camp_drive.MINIMAP
    tiles = {"map": np.zeros((mh, mw, 3), np.uint8), "speed": np.zeros((h, w, 3), np.uint8)}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.get)))
    car = camp_drive.CampCar(None, source, (.6196, .461), 0.)
    car.waypoint = routes.build_demo_route()[number-1], waypoint
    road = Mock(return_value=(.613, .457))
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", road)
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 15)
    monkeypatch.setattr(camp_drive, "arrow", lambda *a, **k: 0.)
    car.speed = 15.
    car.previous -= .15
    await car.measure()
    road.assert_not_called()
    assert car.position[0] == pytest.approx(.6196)
    assert car.position[1] < .460
    car.travel = .10
    await car.measure()
    road.assert_called_once()


@pytest.mark.parametrize("number,index,travel,limit", [
    (2, 5, .01, .22), (2, 8, .105, .22), (3, 1, .146, .22), (3, 2, .19, .22),
    (4, 13, .05, .22), (4, 15, .11, .22), (5, 1, .14, .22), (5, 2, .18, .22),
    (6, 9, .01, .26), (6, 10, .05, .26), (6, 11, .08, .26), (6, 13, .17, .26),
    (7, 1, .19, .26), (7, 2, .24, .26),
    (7, 3, .04, .22), (7, 6, .18, .22), (10, 2, .01, .125), (10, 4, .075, .125),
    (16, 4, .01, .22), (16, 7, .089, .22), (16, 11, .17, .22),
    *((17, i, .1167, .15) for i in (9, 10, 12, 13, 14, 15)),
])
async def test_narrow_approaches_keep_their_stopped_map_anchors(monkeypatch, number, index, travel, limit):
    # At the last 17.15 sample the estimate was x=.5392. The parked map
    # showed .5499, with only 3 degrees of yaw during braking.
    leg = routes.build_demo_route()[number-1]
    car = camp_drive.CampCar(None, None, (.5484, .6151), 0.)
    car.waypoint = leg, index
    car.travel = travel
    car.speed = 15.
    tiles = {key: np.zeros((h, w, 3), np.uint8)
             for key, (_, _, w, h) in (("map", camp_drive.MINIMAP), ("speed", camp_drive.METER))}
    car.driving_feedback = AsyncMock(return_value=(SimpleNamespace(tile=tiles.get), False))
    road = Mock(return_value=(.516, .626))
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", road)
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 19)
    monkeypatch.setattr(camp_drive, "arrow", lambda *a, **k: 0.)
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: 100.))
    car.previous = 99.8
    await car.measure()
    road.assert_not_called()
    assert car.position == pytest.approx((.5484, .6151 - 17. * .00087 * .2))
    car.travel = limit
    await car.measure()
    road.assert_called_once()


async def test_barracks_get_a_stopped_fix_before_entering_the_narrow_lane(monkeypatch):
    leg = routes.build_demo_route()[1]
    car = camp_drive.CampCar(SimpleNamespace(), None, leg.points[4], 275.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.171, .857)))
    car.keys = AsyncMock(side_effect=RuntimeError("west"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="west"):
        await camp_drive.drive_leg(car, leg, (), 4, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 5)


@pytest.mark.parametrize("index,x,y,low,high", [
    (7, .133, .818, 6., 12.), (8, .134, .795, 4., 10.),
    (8, .137, .785, -60., -52.), (8, .126, .774, -68., -62.),
])
async def test_barracks_clear_the_lamp_then_turn_before_the_crates(monkeypatch, index, x, y, low, high):
    leg, following = routes.build_demo_route()[1:3]
    car = camp_drive.CampCar(SimpleNamespace(), None, (x, y), 358.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("aim"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="aim"):
        await camp_drive.drive_leg(car, leg, following.points[1:4], index, False, 5)
    aim, speed = car.keys.await_args.args
    assert low < aim < high and speed <= 12.


async def test_west_fence_uses_one_new_map_before_the_treeline(monkeypatch):
    leg = routes.build_demo_route()[6]
    car = camp_drive.CampCar(SimpleNamespace(), None, leg.points[2], 24.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.278, .535)))
    car.keys = AsyncMock(side_effect=RuntimeError("north"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="north"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 3) and car.keys.await_args.args[0] < 0.


async def test_northeast_approach_begins_left_steer_before_outer_guide(monkeypatch):
    # Recorded heading and speed from the last straight before the turn.
    leg = routes.build_demo_route()[13]
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl))
    car = camp_drive.CampCar(game, None, (.6155, .4586), 3.)
    car.speed = 16.
    car.measure = AsyncMock(side_effect=["10-19", RuntimeError("next frame")])
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="next frame"):
        await camp_drive.drive_leg(car, leg, (), 5, False, 5)
    assert held == {"a"}


async def test_northeast_keeps_left_turn_until_the_gear_change(monkeypatch):
    leg = routes.build_demo_route()[13]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.608, .440), 322.)
    car.speed = 19.
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("arc"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="arc"):
        await camp_drive.drive_leg(car, leg, (), 6, False, 5)
    aim, desired = car.keys.await_args.args
    assert -52. <= aim <= -40. and desired <= 15.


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


@pytest.mark.parametrize(("blocked", "clear", "attempts"), [
    (((.619, .430), 326.), ((.617, .402), 358.), 1),
    (((.619, .432), 293.), ((.613, .399), 348.), 3),
    (((.620, .430), 287.), ((.613, .404), 333.), 3),
    (((.617, .432), 295.), None, 5), (None, None, 0),
])
async def test_northeast_rock_changes_the_reverse_line_only_after_a_parked_fix(monkeypatch, blocked, clear, attempts):
    leg = routes.build_demo_route()[13]
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove),
                          release=AsyncMock(side_effect=held.clear))
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, "map"),
                           capture_evidence=AsyncMock(return_value="scene"))
    # Almost identical pivots in 0aeeb59d and f5ea56d4. The former reversed in one go.
    car = camp_drive.CampCar(game, None, (.607, .426), 309.)
    elapsed = 0.
    pulls = []

    async def measure(*, reverse=False):
        nonlocal elapsed
        if reverse and "s" in held:
            if len(pulls) == attempts and (clear or not blocked):
                car.position, car.heading = (.6576, .4538), 286.5
            else:
                car.position, car.heading = blocked if len(pulls) < attempts else ((.613, .429), 278.)
                elapsed += 4.
        elif not reverse:
            pulls.append(held.copy())
            if not clear:
                # f5ea56d4 moved well clear, then reversed back onto the rock.
                car.position, car.heading = (.594, .422), 290.
            elif len(pulls) == attempts:
                car.position, car.heading = clear
            else:
                elapsed += 5.  # Still pinned. Recheck the map before moving again.
        return "zero"

    car.measure = measure
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time=lambda: 0., time_ns=lambda: 1))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=np.zeros((1080, 1920, 3), np.uint8)))
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(side_effect=lambda _: (car.position, car.heading)))
    run = camp_drive.drive_leg(car, leg, (), len(leg.points)-1, False, 5)
    if blocked and not clear:
        with pytest.raises(camp_drive.TaskError, match="东北角倒车仍受阻，停车地图距示范停点 0.051"):
            await run
        assert not game.camp_waits
    else:
        result = await run
        assert result.completed and result.stuck_recoveries == attempts
        assert game.camp_waits[0]["map_pose"]["position"] == (.6576, .4538)
    assert ctl.key_down.await_args_list[0].args == ("s",)
    assert pulls == [{"d", "w"} if i % 2 == 0 else {"w"} for i in range(attempts)]
    assert not held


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
        assert result.completed and result.stuck_recoveries == 2 and directions == [278., 308.]
        car.wait_at_stop.assert_awaited_once()
    else:
        with pytest.raises(camp_drive.TaskError, match="未能前移腾位"):
            await camp_drive.drive_leg(car, leg, (), index, False, 5)
        assert directions == [278., 308., 278., 278., 278.]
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
        assert allow_reverse_correction == (car.position == start)
        if car.position == start:
            return False
        assert abs(car.position[0] - routes.CAMP_NORTHEAST_BAY[0]) <= .012
    car.measure, car.wait_at_stop = measure, AsyncMock(side_effect=stop)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), index, False, 1)
    assert result.completed and result.stuck_recoveries == 1
    car.relocalize.assert_awaited_once()
    gears = [c.kwargs.get("reverse", False) for c in car.keys.await_args_list]
    assert gears == sorted(gears) and {True, False} == set(gears)
    assert car.wait_at_stop.await_count == 2


def test_northeast_reverse_checks_rear_path_along_diagonal_lane():
    # At the same position the rear either tracks the dirt or cuts into the wall.
    assert not camp_drive.northeast_reverse_needs_runup((.6421, .4288), 298.)
    assert camp_drive.northeast_reverse_needs_runup((.6421, .4288), 243.)
    assert not camp_drive.northeast_reverse_needs_runup((.6615, .4500), 286.5)
    assert camp_drive.northeast_reverse_needs_runup((.745, .476), 297.)


@pytest.mark.parametrize("escapes", [True, False])
async def test_northeast_resumed_reverse_aligns_and_retries_on_stopped_maps(monkeypatch, escapes):
    leg = routes.build_demo_route()[13]
    index = leg.points.index(routes.CAMP_NORTHEAST_BAY)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, frame),
                           capture_evidence=AsyncMock(return_value="frame"))
    # Stopped after the freeze, and after the first unsuccessful correction.
    wall = ((.6489, .4250), 218.5)
    offset = ((.6421, .4288), 243.)
    centred = ((.6566, .4471), 276.)
    car = camp_drive.CampCar(game, None, *wall)
    car.keys = AsyncMock(return_value=1)
    car.relocalize = AsyncMock()
    forward = iter([((.633, .437), 233.), ((.628, .448), 274.)] * 2)
    reverse_poses = iter([offset, centred if escapes else offset])

    async def measure(*, reverse=False):
        if not reverse:
            car.position, car.heading = next(forward)
        elif car.keys.await_count and car.keys.await_args.kwargs.get("reverse"):
            car.position, car.heading = next(reverse_poses)
        return "zero"

    car.measure = measure
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(side_effect=lambda _: (car.position, car.heading)))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=frame))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    if escapes:
        result = await camp_drive.drive_leg(car, leg, (), index, False, 2)
        assert result.completed and result.stuck_recoveries == 2
        assert len(game.camp_waits) == 1 and game.camp_waits[0]["position"] == centred[0]
    else:
        with pytest.raises(camp_drive.TaskError, match="未确认出库空间"):
            await camp_drive.drive_leg(car, leg, (), index, False, 2)
        assert not game.camp_waits
    commands = car.keys.await_args_list
    # At x=.633 the car still points across the lane. Keep going forward.
    assert [call.kwargs.get("reverse", False) for call in commands] == [False, False, True] * 2
    assert commands[0].args[0] == pytest.approx(268.4, abs=.2)
    assert commands[1].args[0] == pytest.approx(285.3, abs=.2)
    assert game.patrol_map_relocalizations == 3


async def test_northeast_uses_parked_lane_and_position_before_crediting_stop(monkeypatch):
    leg = routes.build_demo_route()[13]
    index = leg.points.index(routes.CAMP_NORTHEAST_BAY)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0, camp_waits=[], last_parked_world_map=(0, None, frame),
                           capture_evidence=AsyncMock(return_value="frame"))
    car = camp_drive.CampCar(game, None, routes.CAMP_NORTHEAST_BAY, 281.)
    poses = [((.643, .442), 203.), ((.669, .430), 309.), ((.745, .476), 297.),
             ((.6615, .4500), 286.5), ((.6431, .4511), 273.)]
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(side_effect=poses))
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=frame))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    for position, _ in poses[:-2]:
        assert await car.wait_at_stop(leg, index) is False
        assert not game.camp_waits and car.position == position
    for position, _ in poses[-2:]:
        await car.wait_at_stop(leg, index)
        assert game.camp_waits[-1]["map_pose"]["position"] == position
    assert game.patrol_map_relocalizations == len(poses)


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
            car.speed = 3. if car.position[0] == .418 else 10.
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
    assert commands[0] == 281.
    assert 200. < commands[1] < 220.  # Turn before the straight reverse builds speed.
    assert 195. < commands[2] < 235. and 190. < commands[3] < 210.
    assert abs(commands[4] - 180.) <= 6.  # Unwind before reaching the sign.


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
    assert speed <= 13. and not car.keys.await_args.kwargs["reverse"]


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
    assert [round(call.args[1], 2) for call in car.keys.await_args_list] == [16., 15.6, 8.45]
    assert all(call.args[0] == 278. and call.kwargs["reverse"] for call in car.keys.await_args_list)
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
        assert parked.position == sign and (aim, travel, seconds) == (174., .022, 5.)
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
        with pytest.raises(camp_drive.TaskError, match="未能前移腾位"):
            await camp_drive.drive_leg(car, leg, (), index, False, budget)
        car.wait_at_stop.assert_not_awaited()
    else:
        result = await camp_drive.drive_leg(car, leg, (), index, False, budget)
        assert result.completed and result.stuck_recoveries == 5
        car.wait_at_stop.assert_awaited_once_with(leg, index, allow_reverse_correction=False)
    assert len(actions) == budget
    assert actions[0] == ("forward", 162., .022, 5.)
    if budget > 1:
        assert actions[1][1] < 149.
    assert all(action == ("forward", 211., .022, 5.) for action in actions[2:])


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
        assert reverse and desired <= 6. and 200. < aim < 222.
        car.position = (.436, .350)
        return 1
    car.wait_at_stop = AsyncMock(side_effect=wait)
    car.keys = AsyncMock(side_effect=creep)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, leg, (), index, False, 3)
    assert result.completed and car.wait_at_stop.await_count == 2
    car.keys.assert_awaited_once()


@pytest.mark.parametrize("point", [(.4405, .3535), (.4411, .3537), (.438, .357), (.442, .369), (.446, .370),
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
    car.speed = 16. if point == (.446, .370) else 13. if east_shoulder else 0.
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
        assert 180. < car.keys.await_args.args[0] % 360. < 195.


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


@pytest.mark.parametrize("heading,after", [
    (267., (.482, .798)), (267., (.466, .792)), (267., (.482, .831)),
    (287., None), (302., None),
])
async def test_south_entrance_checks_runup_before_hitting_the_inside_rock(monkeypatch, heading, after):
    leg = routes.build_demo_route()[11]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, leg.points[8], 252.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("north turn"))

    async def parked(*_, **kwargs):
        car.position, car.heading = (.466, .792), heading

    async def retreat(*_, **kwargs):
        car.position, car.heading = after, 294.

    car.wait_at_stop = AsyncMock(side_effect=parked)
    back = AsyncMock(side_effect=retreat)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive, "fail_parked_leg", AsyncMock(side_effect=RuntimeError("no clearance")))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    clear = after is None or after == (.482, .798)
    with pytest.raises(RuntimeError, match="north turn" if clear else "no clearance"):
        await camp_drive.drive_leg(car, leg, (), 8, False, 1)
    if after is None:
        back.assert_not_awaited()
    else:
        back.assert_awaited_once_with(car, 297., axis=0, stop_at=.481, seconds=3.)
    if clear:
        assert car.waypoint == (leg, 9) and car.keys.await_args.args[1] <= 9.
    else:
        car.keys.assert_not_awaited()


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


async def test_barracks_exit_stays_west_until_clear_of_the_rock(monkeypatch):
    leg = routes.build_demo_route()[2]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.094, .742), 280.)
    car.speed = 15.
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured driving command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured driving command"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    assert 255. < car.keys.await_args.args[0] % 360. < 270.


async def test_west_tower_reanchors_before_the_grass_and_keeps_the_marked_stop(monkeypatch):
    leg = routes.build_demo_route()[2]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, (.053, .650), 358.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("steer onto dirt"))

    async def parked():
        car.position = (.034, .633)

    car.relocalize = AsyncMock(side_effect=parked)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steer onto dirt"):
        await camp_drive.drive_leg(car, leg, (), 6, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 7)
    assert 30. < car.keys.await_args.args[0] < 40.


async def test_west_tower_departure_uses_stopped_fix_and_turns_east_before_forward_progress(monkeypatch):
    leg = routes.build_demo_route()[2]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, leg.points[8], 4.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("first command"))

    async def parked(*_, **kwargs):
        car.position, car.heading = (.045, .585), 8.

    async def reverse(*_, **kwargs):
        car.position, car.heading = (.041, .612), 17.

    car.wait_at_stop = AsyncMock(side_effect=parked)
    back = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="first command"):
        await camp_drive.drive_leg(car, leg, (), 8, False, 5)
    back.assert_awaited_once_with(car, 0., axis=1, stop_at=.616, seconds=4.)
    aim, speed = car.keys.await_args.args
    assert 35. < aim < 49. and speed <= 13. and car.waypoint == (leg, 9)


@pytest.mark.parametrize("point,heading", [((.058, .575), 358.), ((.052, .564), 16.), ((.047, .586), 180.)])
def test_west_tower_does_not_back_across_the_post_or_from_the_clear_lane(point, heading):
    assert not camp_drive.at_west_tower(point, heading)


async def test_west_tower_requires_confirmed_clearance_and_honours_budget(monkeypatch):
    leg = routes.build_demo_route()[2]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.047, .586), 10.)
    back = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive, "fail_parked_leg", AsyncMock(side_effect=RuntimeError("blocked")))
    with pytest.raises(RuntimeError, match="blocked"):
        await camp_drive.back_from_west_tower(car, leg, 9, 4, 5)
    back.assert_awaited_once()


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


@pytest.mark.parametrize("pressed", [{"a", "w"}, {"w"}, {"s"}])
async def test_east_bank_releases_motion_while_saving_bridge_photo(monkeypatch, pressed):
    legs = routes.build_demo_route()[9:11]
    held = set()
    ctl = SimpleNamespace(held=held, release=AsyncMock(side_effect=held.clear))
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl))
    source = SimpleNamespace(set_extra_regions=lambda *_args, **_kw: None, close=AsyncMock())
    monkeypatch.setattr(camp_drive, "VideoTileSource", lambda *_args, **_kw: source)
    turns = []
    async def drive(car, leg, following, first, final, retries):
        held.update(pressed)
        turns.append(following)
        return leg
    async def checkpoint(_leg):
        assert not held
    monkeypatch.setattr(camp_drive, "drive_leg", drive)
    await camp_drive.cruise_circuit(game, legs, start_position=legs[0].start,
                                    initial_heading=180., on_leg_done=checkpoint)
    assert turns[0] == legs[1].points[1:4]
    assert (11, 2) in camp_drive.WAIT_POINTS


@pytest.mark.parametrize(("number", "index", "position", "heading", "limit"), [
    (6, 10, (.138, .432), 175., 13.),
    (6, 11, (.142, .505), 146., 15.),
    (6, 12, (.166, .537), 153., 15.),
    (7, 1, (.200, .585), 114., 15.),
    (7, 2, (.222, .584), 95., 15.),
    (7, 3, (.242, .554), 44., 19.),
    (7, 5, (.274, .462), 9., 23.),
    (8, 2, (.628, .265), 70., 23.),
    (14, 3, (.614, .529), 354., 17.),
])
async def test_circuit_slows_before_the_fence_bank_and_rubble(monkeypatch, number, index, position, heading, limit):
    leg = routes.build_demo_route()[number-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, position, heading)
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("controlled"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="controlled"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    assert car.keys.await_args.args[1] <= limit


async def test_fork_resets_downhill_drift_at_the_crates_before_the_bank(monkeypatch):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.13437, .41034), 174.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.141, .420)))
    car.keys = AsyncMock(side_effect=RuntimeError("bend"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="bend"):
        await camp_drive.drive_leg(car, leg, (), 8, False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, 9)
    assert 180. < car.keys.await_args.args[0] < 196.


@pytest.mark.parametrize("index,point,low,high", [
    (8, (.1411, .3946), 181., 190.),
    (9, (.135, .4179), 179., 184.),
    (10, (.144, .4451), 190., 197.),
    (10, (.1378, .4683), 182., 192.),
    (10, (.134, .481), 179., 183.),
    (11, (.135, .495), 130., 155.),
])
async def test_west_ridge_drives_down_the_dirt_before_turning_east(monkeypatch, index, point, low, high):
    leg = routes.build_demo_route()[5]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, 174.)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("ridge"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="ridge"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    aim, speed = car.keys.await_args.args
    assert low < aim % 360. < high and speed <= 15.
    car.relocalize.assert_not_awaited()


@pytest.mark.parametrize("index,point,heading,low,high", [
    (12, (.175, .553), 161., 137., 149.), (13, (.1916, .574), 113.7, 75., 100.),
])
async def test_fork_turns_away_from_island_before_handoff(monkeypatch, index, point, heading, low, high):
    ridge, shallow = routes.build_demo_route()[5:7]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.speed = 21.
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="turn"):
        await camp_drive.drive_leg(car, ridge, shallow.points[1:4], index, False, 5)
    aim, speed = car.keys.await_args.args
    assert low < aim < high and speed <= 15.


async def test_hairpin_hands_off_on_outgoing_road_instead_of_circling_back(monkeypatch):
    ridge, shallow = routes.build_demo_route()[5:7]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.206, .578), 105.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=AssertionError("turning back towards the trees"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, ridge, shallow.points[1:4], len(ridge.points)-1, False, 5)
    assert result.completed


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


@pytest.mark.parametrize(("leg", "index", "position"), [(3, 8, (.068, .579)), (4, 7, (.185, .161))])
async def test_marked_stop_waits_the_same_time_with_and_without_red_screen_objects(monkeypatch, leg, index, position):
    road = np.zeros((1080, 1920, 3), np.uint8)
    with_red = road.copy()
    with_red[312:320, 500:580] = (22, 30, 225)
    brake = AsyncMock(side_effect=[road, with_red])
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", lambda *_args, **_kwargs: (.185, .146))
    sleep = AsyncMock()
    monkeypatch.setattr(camp_drive.asyncio, "sleep", sleep)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda *_: None),
                           camp_waits=[], capture_evidence=AsyncMock(return_value=None),
                           last_parked_world_map=(0, None, road), patrol_map_relocalizations=0)
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=(position, 19.)))
    car = camp_drive.CampCar(game, None, (.4, .4), 60.)
    for _ in range(2):
        await car.wait_at_stop(routes.build_demo_route()[leg-1], index)
    assert brake.await_count == 2
    assert [args.args[0] for args in sleep.await_args_list] == pytest.approx([6., 6.], abs=.06)
    assert [(w["leg"], w["waypoint"]) for w in game.camp_waits] == [(leg, index)] * 2
    assert game.patrol_map_relocalizations == 2 and car.position == position


async def test_northeast_bridge_uses_crawl_speed_until_measured_east_bank(monkeypatch):
    leg = routes.build_demo_route()[8]
    exit_x, exit_y = leg.end
    samples = iter([((.852, .311), 161.), (leg.points[3], 155.), (leg.points[4], 155.),
                    ((exit_x-.007, exit_y-.014), 155.), ((exit_x+.002, exit_y+.004), 155.),
                    ((exit_x+.003, exit_y+.006), 155.)])
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None)), None, leg.points[2], 161.)
    async def measure(**_):
        car.position, car.heading = next(samples)
        return "10-19"
    def parked():
        if car.relocalize.await_count == 1:
            assert car.position == (exit_x-.007, exit_y-.014)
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
    ((.835, .712), 246., 1),
    ((.842, .714), 240., 1),
    ((.813, .720), 262., 2),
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


@pytest.mark.parametrize("point", [(.755, .715), (.738, .712), (.728, .715)])
async def test_southeast_bridge_holds_its_axis_after_the_drum_stop(monkeypatch, point):
    leg = routes.build_demo_route()[10]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, 255.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    aim, speed = car.keys.await_args.args
    assert aim == camp_drive.SOUTHEAST_BRIDGE_AXIS and speed <= 12.


async def test_southeast_exit_corrects_south_drift_without_braking_while_steering():
    controls = SimpleNamespace(held={"w"}, key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls))
    car = camp_drive.CampCar(game, None, (.762, .720), 258.)
    car.waypoint = (routes.build_demo_route()[10], 3)
    course = camp_drive.southeast_exit_course(car.position)
    assert 4. < routes.angle_diff_deg(course, camp_drive.SOUTHEAST_BRIDGE_AXIS) <= 9.
    car.heading, car.speed, car.yaw_rate = 267., 22., -36.
    await car.keys(camp_drive.SOUTHEAST_BRIDGE_AXIS, 12.)
    controls.key_up.assert_awaited_once_with("w")
    controls.key_down.assert_awaited_once_with("d")
    controls.key_down.reset_mock()
    car.heading, car.speed, car.yaw_rate = 269., 8., 0.
    car.slow_until = float("inf")
    await car.keys(camp_drive.SOUTHEAST_BRIDGE_AXIS, 12.)
    controls.key_down.assert_not_awaited()
    assert controls.key_up.await_count == 2


@pytest.mark.parametrize("index,x,y,low,high", [
    (3, .911, .492, 161., 164.),  # after reversing from the drums
    (3, .924, .507, 178., 181.),  # alongside the raised platform
    (4, .924, .548, 190., 195.),  # back towards the original fork
])
async def test_east_bank_passes_east_of_the_drums(monkeypatch, index, x, y, low, high):
    leg = routes.build_demo_route()[9]
    car = camp_drive.CampCar(SimpleNamespace(), None, (x, y), 178.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("steer"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steer"):
        await camp_drive.drive_leg(car, leg, (), index, False, 5)
    aim, desired = car.keys.await_args.args
    assert low < aim < high and desired <= 18.


async def test_east_bank_slows_before_the_fork_and_brakes_without_steering(monkeypatch):
    controls = SimpleNamespace(held={"w", "d"}, key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls))
    leg = routes.build_demo_route()[9]
    car = camp_drive.CampCar(game, None, (.915, .537), 175.)
    car.waypoint = (leg, 4)
    car.speed = 28.
    await car.keys(186., 18.)
    assert {args.args[0] for args in controls.key_up.await_args_list} == {"d", "w"}
    controls.key_down.assert_awaited_once_with("Space")
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("approach"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="approach"):
        await camp_drive.drive_leg(car, leg, (), 4, False, 5)
    assert car.keys.await_args.args[1] <= 18.


@pytest.mark.parametrize(("point", "heading", "expected"), [
    ((.908262, .491871), 183.01, True),
    ((.908262, .491871), 3., False),    # turned back north
    ((.862, .538), 29., False),         # inner fork
    ((.880, .492), 183., False),        # outside the lane
    ((.828, .710), 265., False),        # bridge mouth
    ((.907, .506), 184., False),        # still within .075 of P4–P5
    ((.912, .487), 184., False),        # behind P2, clamped projection misleading
    ((.917, .534), 184., False),        # already on the usual P3–P6 window
])
def test_east_bank_reverse_uses_only_the_previous_southbound_segment(point, heading, expected):
    points = routes.build_demo_route()[9].points
    assert camp_drive.east_bank_reverse_rejoin(point, heading, points) is expected


def test_east_bank_reverse_projection_boundaries():
    # An axis-aligned lane separates the cutoffs from map rounding and neighbouring bends.
    points = (None, None, (0., 0.), (0., .1), (0., .2), (0., .3), (0., .4))
    rejoin = camp_drive.east_bank_reverse_rejoin
    assert rejoin((.023, 0.), 100., points)
    assert rejoin((-.023, .05), 260., points)
    assert not rejoin((.023001, .05), 180., points)
    assert not rejoin((0., .05), 260.001, points)
    assert not rejoin((0., .05), 99.999, points)
    assert not rejoin((0., -.000001), 180., points)
    assert not rejoin((0., .100001), 180., points)
    assert not rejoin((0., .078), 180., points)  # existing window takes priority


@pytest.mark.parametrize(("first", "repeat"), [(1, False), (3, False), (4, False), (1, True)])
async def test_east_bank_stalled_10_5_reuses_reverse_map_once(monkeypatch, first, repeat):
    leg = routes.build_demo_route()[9]
    now = 0.
    log, orders, map_reads = [], [], []
    ctl = SimpleNamespace(held=set(), release=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(log=log.append), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0, capture_evidence=AsyncMock(return_value="stop.png"))
    before = ((.907, .506), 184.)
    after = ((.908262, .491871), 183.01)
    expected = first <= 3

    async def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(
        monotonic=lambda: now, time=lambda: now, time_ns=lambda: int(now * 1e9)))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", sleep)
    car = camp_drive.CampCar(game, None, leg.points[first], 184.)
    car.wait_at_stop = AsyncMock()
    # Follow the real reverse, braking and relocalization paths. On returning
    # from the stopped map the next measurement retains its exact position.
    attempts = 2 if repeat else 1
    samples = [(i, leg.points[i]) for i in range(first, 5)]
    for attempt in range(attempts):
        samples.extend([(5, (.916, .580)), (5, "reverse")])
        if expected and attempt == 0:
            samples.extend([(3, None), (3, leg.points[3]), (4, leg.points[4])])
    success = expected and not repeat
    if success:
        samples.extend((i, leg.points[i]) for i in (5, 6, 6, 7, 8))
    else:
        samples.append((5, None))

    async def measure(*, reverse=False):
        index, sample = samples.pop(0)
        assert car.waypoint == (leg, index)
        assert reverse == (sample == "reverse")
        if reverse:
            car.position = (.908, .485)  # rolling estimate is not the stopped fix
        elif sample is not None:
            car.position = sample
            if sample == (.916, .580):
                await sleep(4.)
        return "zero"

    async def keys(aim, speed, *, reverse=False):
        orders.append((car.waypoint[1], reverse, len(map_reads)))
        if not reverse:
            assert car.position == after[0] and 155. < aim % 360. < 195.
        return 1

    fixes = iter([before, after] * attempts + ([(leg.points[6], 213.)] if success else [after]))

    async def read_map(game):
        map_reads.append(car.waypoint[1])
        game.last_parked_world_map = (now, None, "map")
        return next(fixes)

    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", read_map)
    car.measure, car.keys = measure, keys
    run = camp_drive.drive_leg(car, leg, (), first, False, 5)
    if success:
        result = await run
        assert result.completed and result.stuck_recoveries == 1
        assert map_reads == [5, 5, 6]  # only the normal bridge turn after the two fixes
    else:
        with pytest.raises(camp_drive.TaskError, match="南行道路"):
            await run
        assert game.capture_evidence.await_count == 2
    assert not samples
    assert car.wait_at_stop.await_count == int(first == 1)
    assert sum("接回 10.3" in line for line in log) == int(expected)
    assert sum("实退 0.014" in line for line in log) == attempts
    assert orders == [(5, True, 1)] + ([(3, False, 2)] if expected else []) + (
        [(5, True, 3)] if repeat else [])


@pytest.mark.parametrize("on_road", [True, False])
async def test_east_bank_rechecks_reversed_heading_before_throttle(monkeypatch, on_road):
    leg = routes.build_demo_route()[9]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), last_parked_world_map=(0., 0., "map"),
                           capture_evidence=AsyncMock(side_effect=["stop.png", "map.png"]))
    car = camp_drive.CampCar(game, None, (.886, .617), 342.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("continue south"))

    async def parked():
        car.position, car.heading = ((.897, .615), 199.) if on_road else ((.862, .538), 155.)

    car.relocalize = AsyncMock(side_effect=parked)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    if on_road:
        with pytest.raises(RuntimeError, match="continue south"):
            await camp_drive.drive_leg(car, leg, (), 6, False, 5)
        assert car.keys.await_args.args[1] <= 13.
    else:
        with pytest.raises(camp_drive.TaskError, match="南行道路"):
            await camp_drive.drive_leg(car, leg, (), 6, False, 5)
        car.keys.assert_not_awaited()
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize("leg_number", [3, 10, 11, 12, 15])
async def test_narrow_road_inputs_are_released_while_the_next_sample_is_still_pending(monkeypatch, leg_number):
    released = asyncio.Event()
    ctl = SimpleNamespace(held={"w", "d"}, release=AsyncMock(side_effect=released.set))
    game = SimpleNamespace(browser=SimpleNamespace(input=ctl), ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, (.902, .634), 212.)
    car.waypoint = routes.build_demo_route()[leg_number-1], 3
    car.previous -= .38

    async def slow_sample(*_):
        await asyncio.wait_for(released.wait(), timeout=1.)
        return "fresh", False

    monkeypatch.setattr(camp_drive, "driving_sample", slow_sample)
    assert await car.driving_feedback() == ("fresh", False)
    ctl.release.assert_awaited_once()
    assert car.straight_until > car.previous and car.slow_until > car.straight_until


async def test_prompt_bridge_sample_does_not_release_or_replace_a_video_error(monkeypatch):
    ctl = SimpleNamespace(held={"w"}, release=AsyncMock())
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.902, .634), 212.)
    car.waypoint = routes.build_demo_route()[9], 5
    read = AsyncMock(return_value=("fresh", False))
    monkeypatch.setattr(camp_drive, "driving_sample", read)
    assert await car.driving_feedback() == ("fresh", False)
    read.side_effect = camp_drive.TaskError("no_video", "no video")
    with pytest.raises(camp_drive.TaskError, match="no video"):
        await car.driving_feedback()
    ctl.release.assert_not_awaited()


async def test_east_bank_does_not_accelerate_into_a_sharp_turn_at_speed():
    ctl = SimpleNamespace(held={"w"}, key_down=AsyncMock(), key_up=AsyncMock())
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.886, .617), 342.)
    car.waypoint = routes.build_demo_route()[9], 6
    car.speed = 9.
    await car.keys(187., 13.)
    ctl.key_up.assert_awaited_once_with("w")
    ctl.key_down.assert_awaited_once_with("a")


@pytest.mark.parametrize(("pose", "ok"), [
    (((.898, .578), 245.), True),
    (((.862, .538), 29.), False),    # unchanged stopped map
    (((.875, .578), 245.), False),   # still on the spur
    (((.898, .578), 10.), False),    # nose faces back north
])
async def test_stopped_east_fork_recovers_only_via_verified_clearance_and_heading(monkeypatch, pose, ok):
    leg = routes.build_demo_route()[9]
    ctl = SimpleNamespace(release=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           last_parked_world_map=(0., 0., "map"),
                           capture_evidence=AsyncMock(side_effect=["stop.png", "map.png"]))
    car = camp_drive.CampCar(game, None, (.886, .617), 342.)
    fixes = iter([((.862, .538), 29.), pose])

    async def stopped():
        car.position, car.heading = next(fixes)

    async def sample(*, reverse=False):
        if reverse:
            car.position = (.897, .578)  # rolling estimate never authorizes the rejoin
        return "zero"

    async def command(aim, speed, *, reverse=False):
        if not reverse:
            raise RuntimeError("resume")
        assert aim == 248. and speed <= 8.

    car.keys = AsyncMock(side_effect=command)
    car.measure = sample
    car.relocalize = AsyncMock(side_effect=stopped)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    if ok:
        with pytest.raises(RuntimeError, match="resume"):
            await camp_drive.drive_leg(car, leg, (), 5, False, 5)
        assert car.waypoint == (leg, 5)
        assert car.keys.await_count == 2
    else:
        with pytest.raises(camp_drive.TaskError, match="停车地图"):
            await camp_drive.drive_leg(car, leg, (), 5, False, 5)
        car.keys.assert_awaited_once()
    assert car.relocalize.await_count == 2
    ctl.release.assert_awaited_once()


@pytest.mark.parametrize("moved", [False, True])
async def test_southeast_exit_rechecks_yaw_before_gas_and_requires_stopped_retreat(monkeypatch, moved):
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), last_parked_world_map=(0., 0., "map"),
                           capture_evidence=AsyncMock(side_effect=["stop.png", "map.png"]))
    car = camp_drive.CampCar(game, None, (.731, .718), 245.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("forward"))

    async def stopped():
        car.position, car.heading = (.732, .727), 239.

    async def reverse(car, aim, axis, *, stop_at, seconds):
        assert aim == camp_drive.SOUTHEAST_BRIDGE_AXIS and axis == 0
        assert stop_at == pytest.approx(.746, abs=.001) and seconds <= 2.5
        car.position, car.heading = ((.746, .721) if moved else (.7325, .7273)), 254.

    car.relocalize = AsyncMock(side_effect=stopped)
    back = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    monkeypatch.setattr(camp_drive, "reverse_past_obstacle", AsyncMock(side_effect=AssertionError))
    if moved:
        with pytest.raises(RuntimeError, match="forward"):
            await camp_drive.drive_leg(car, leg, (), 3, False, 5)
        assert back.await_count == 1 and car.waypoint == (leg, 3)
    else:
        with pytest.raises(camp_drive.TaskError) as failure:
            await camp_drive.drive_leg(car, leg, (), 3, False, 5)
        assert failure.value.code == "overworld_v2_bridge_off_deck"
        assert failure.value.details["map_evidence"] == "map.png"
        assert back.await_count == 2
        car.keys.assert_not_awaited()
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize("pose", [((.732, .727), 300.), ((.732, .734), 245.), ((.732, .727), 190.)])
async def test_southeast_exit_never_backs_across_the_rail(monkeypatch, pose):
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(last_parked_world_map=(0., 0., "map"), capture_evidence=AsyncMock())
    car = camp_drive.CampCar(game, None, *pose)
    back = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", back)
    with pytest.raises(camp_drive.TaskError, match="桥面净空"):
        await camp_drive.realign_southeast_exit(car, leg, 3, 1, 5)
    back.assert_not_awaited()


async def test_southeast_bridge_advances_past_offset_guide_to_west_bank(monkeypatch):
    leg = routes.build_demo_route()[10]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.710, .706), 267.)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    assert car.waypoint == (leg, 4)


@pytest.mark.parametrize("point, heading, index, low, high", [
    ((.884, .701), 197., 7, 245., 260.),   # NAS8 stopped south of the bend
    ((.884, .700), 194., 7, 245., 260.),   # NAS3 same overshoot
    ((.882, .682), 203., 7, 230., 240.),   # NAS7 still needs the full turn
    ((.881, .694), 197., 7, 248., 260.),   # Local28
])
async def test_east_bank_uses_the_stopped_turn_fix_before_aiming_at_the_bridge(
        monkeypatch, point, heading, index, low, high):
    leg = routes.build_demo_route()[9]
    car = camp_drive.CampCar(SimpleNamespace(), None, routes.EAST_BANK_BRIDGE_TURN, heading)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", point))
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="command"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.EAST_BANK_BRIDGE_TURN), False, 5)
    car.relocalize.assert_awaited_once()
    assert car.waypoint == (leg, index)
    aim, speed = car.keys.await_args.args
    assert low <= aim % 360. <= high and speed <= 13.


@pytest.mark.parametrize(("guide", "point", "heading"), [
    (6, (.815, .719), 280.),
    (6, (.808319, .718885), 267.99),
    (7, (.808319, .718885), 267.99),
])
async def test_late_east_turn_stops_on_verified_bridge_mouth_without_crediting_the_crossing(
        monkeypatch, guide, point, heading):
    east, bridge = routes.build_demo_route()[9:11]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, point, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=AssertionError("do not chase the missed turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    result = await camp_drive.drive_leg(car, east, bridge.points[1:3], guide, False, 5)
    car.relocalize.assert_awaited_once()
    assert result.completed and not result.bridge_events
    assert (bridge.index, 2) in camp_drive.WAIT_POINTS


@pytest.mark.parametrize(("point", "heading"), [
    ((.834, .714), 270.),  # still on shore
    ((.812, .728), 270.),  # outside the lane
    ((.812, .719), 239.),  # crossing the axis at an angle
    ((.812, .719), 90.),   # facing east
    ((.770, .715), 270.),  # near the mandatory stop
])
def test_east_guide_recovery_requires_the_westbound_mouth(point, heading):
    assert not camp_drive.on_east_bridge_mouth(point, heading)


async def test_rolling_estimate_cannot_override_stopped_east_bank_map(monkeypatch):
    east, bridge = routes.build_demo_route()[9:11]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))
    car = camp_drive.CampCar(game, None, (.815, .719), 280.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.852, .727)))
    car.keys = AsyncMock(side_effect=RuntimeError("continue on shore"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="continue on shore"):
        await camp_drive.drive_leg(car, east, bridge.points[1:3], 6, False, 5)
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize(("point", "heading"), [
    ((.830, .694), 183.),  # already past the approach marker
    ((.844, .695), 249.),  # north of the marker, before coasting onto the bridge
])
async def test_east_apron_stops_for_a_map_instead_of_turning_back_to_a_missed_marker(monkeypatch, point, heading):
    leg = routes.build_demo_route()[9]
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()))
    car = camp_drive.CampCar(game, None, point, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=AssertionError("do not steer away from the bridge"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    brake = AsyncMock()
    monkeypatch.setattr(camp_drive, "_brake_to_rest", brake)
    await camp_drive.drive_leg(car, leg, (routes.SOUTHEAST_BRIDGE_ENTRY,), len(leg.points)-1, False, 5)
    brake.assert_awaited_once_with(game, "Space")


def test_bridge_requires_alignment_on_the_deck_but_allows_turning_room_on_the_bank():
    # The first trial went into the water from the north lip despite a clear map.
    assert camp_drive.unsafe_bridge_entry((.820, .705), 246.)
    assert camp_drive.unsafe_bridge_entry((.820, .707), 246.)
    assert camp_drive.unsafe_bridge_entry((.820, .705), 268.)
    assert not camp_drive.unsafe_bridge_entry((.820, .714), 261.)
    assert not camp_drive.unsafe_bridge_entry((.835, .708), 243.)
    assert not camp_drive.unsafe_bridge_entry((.837, .717), 248.)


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
    ((.832, .714), 156.), ((.830, .695), 154.),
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


@pytest.mark.parametrize("start, heading, stopped", [
    ((.818, .734), 278., ((.848, .735), 72.)),   # NAS8 overturned beside the bridge
    ((.853, .665), 287., ((.871, .670), 350.)),  # no room to back up or turn onto the road
])
async def test_bridge_recovery_stops_on_last_map_without_reversing_west_or_reopening(
        monkeypatch, start, heading, stopped):
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove),
                          release=AsyncMock(side_effect=held.clear))
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0, last_parked_world_map=(None, stopped[0], "stopped map"),
                           capture_evidence=AsyncMock(side_effect=["scene.png", "map.png"]))
    car = camp_drive.CampCar(game, None, start, heading)
    async def measure(*, reverse):
        assert reverse and "s" in held
        car.position = (.872, stopped[0][1])
    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=stopped))
    with pytest.raises(camp_drive.TaskError) as failed:
        await camp_drive.back_to_east_apron(car, 0, 5)
    assert not held and failed.value.details["map_pose"] == {"position": stopped[0], "heading": stopped[1]}
    assert failed.value.details["map_evidence"] == "map.png"
    assert [cmd.args[0] for cmd in ctl.key_down.await_args_list].count("s") == 1
    assert game.patrol_map_relocalizations == 1
    assert sum("东南桥口调位" in c.args[0] for c in game.ctx.log.call_args_list) == 1


@pytest.mark.parametrize("moved", [True, False])
async def test_bridge_east_limit_rejoins_bend_once_and_requires_new_parked_fix(monkeypatch, moved):
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove),
                          release=AsyncMock(side_effect=held.clear))
    bank = ((.8705, .6699), 287.)
    returned = ((.847, .705), 257.)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0, last_parked_world_map=(None, bank[0], "bank map"),
                           capture_evidence=AsyncMock(side_effect=["scene.png", "map.png"]))
    car = camp_drive.CampCar(game, None, *bank)
    poses = iter([((.862, .679), 216.), ((.857, .692), 213.), ((.849, .701), 243.), ((.846, .704), 254.)])
    async def measure(*, reverse=False):
        assert not reverse and "w" in held
        car.position, car.heading = next(poses)
        return "1-9"
    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=returned if moved else bank))
    if moved:
        assert await camp_drive.back_to_east_apron(car, 3, 5) == 4
        assert (car.position, car.heading) == returned
    else:
        with pytest.raises(camp_drive.TaskError) as failed:
            await camp_drive.back_to_east_apron(car, 3, 5)
        assert failed.value.details["map_pose"]["position"] == bank[0]
    keys = [cmd.args[0] for cmd in ctl.key_down.await_args_list]
    assert keys[:2] == ["a", "w"] and "d" in keys and "s" not in keys
    assert not held and game.patrol_map_relocalizations == 1


@pytest.mark.parametrize("entry,heading,returned", [
    ((.834, .702), 252., ((.859, .705), 290.)),
    ((.835, .696), 313., ((.851, .706), 287.)),
])
async def test_bridge_normal_realignments_still_use_reverse_and_reenter(monkeypatch, entry, heading, returned):
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=AsyncMock()),
                           patrol_map_relocalizations=0)
    game.browser.input.held = set()
    car = camp_drive.CampCar(game, None, entry, heading)
    async def measure(*, reverse):
        assert reverse
        car.position = returned[0]
    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=returned))
    assert await camp_drive.back_to_east_apron(car, 0, 5) == 1
    game.browser.input.key_down.assert_any_await("s")
    assert (car.position, car.heading) == returned and game.patrol_map_relocalizations == 1


@pytest.mark.parametrize("pose,heading", [((.832, .714), 156.), ((.830, .695), 154.)])
async def test_south_facing_bridge_start_does_not_back_west_into_the_rail(monkeypatch, pose, heading):
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=AsyncMock()),
                           last_parked_world_map=(None, pose, "entry map"), patrol_map_relocalizations=0,
                           capture_evidence=AsyncMock(side_effect=["scene.png", "map.png"]))
    car = camp_drive.CampCar(game, None, pose, heading)
    car.measure = AsyncMock(return_value="zero")
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=(pose, heading)))
    game.browser.input.held = set()
    game.browser.input.key_down.side_effect = AssertionError("reverse would lead away from the bank")
    with pytest.raises(camp_drive.TaskError, match="未确认倒回东岸"):
        await camp_drive.drive_leg(car, routes.build_demo_route()[10], (), 1, False, 5)
    assert game.patrol_map_relocalizations == 1
    game.browser.input.key_down.assert_not_awaited()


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
    assert await car.wait_at_stop(northwest, index) is False
    for _ in range(2):
        await car.wait_at_stop(northwest, index)
    assert len(game.camp_waits) == 3
    await car.wait_at_stop(northwest, len(northwest.points)-1)
    assert car.position == (.426, .352) and car.heading == 188.
    assert game.camp_waits[-1]['maneuver'] == 'reverse'
    assert game.camp_waits[-1]['map_pose']['position'] == car.position
    ramp = routes.build_demo_route()[-1]
    await car.wait_at_stop(ramp, ramp.points.index(routes.CAMP_SOUTH_RAMP_CREST))
    assert game.camp_waits[-1]['map_pose'] == {'position': (.539, .601), 'heading': 0.}
    await car.wait_at_stop(routes.build_demo_route()[13], 2)
    assert game.camp_waits[-1]['map_pose'] == {'position': (.610, .554), 'heading': 2.}


async def test_checkpoint_write_does_not_delay_steering_and_is_flushed_on_exit(monkeypatch):
    from cloud_nte.runtime.browser import TaskError

    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None), capture_evidence=AsyncMock())
    gate = {"gate": DOORSTEP.point, "heading": 357., "stopped": True}
    current_round = {}
    next_leg = asyncio.Event()
    saved = []
    async def save():
        await asyncio.wait_for(next_leg.wait(), timeout=1.)
        saved.append(True)
    async def drive(game, legs, *, on_leg_done, **_):
        await on_leg_done(SimpleNamespace(leg_index=1, from_name="A", to_name="B", position=(.4, .6),
                                          pulses=1, stuck_recoveries=2))
        next_leg.set()
        raise TaskError("stopped", "test stop")
    monkeypatch.setattr(workflow, "cruise_circuit", drive)
    monkeypatch.setattr(workflow, "set_patrol_reference", AsyncMock())
    with pytest.raises(TaskError, match="test stop"):
        await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults(),
            parked_gate=gate, demonstrated=True, journal=SimpleNamespace(commit=save), current_round=current_round)
    assert saved == [True]
    assert current_round["patrol_photos"][0]["stuck_recoveries"] == current_round["stuck_recoveries"] == 2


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
    ((.573, .636), 20., True),
    ((.573, .636), 344., False),
    ((.579, .636), 17., False),
    ((.573, .650), 20., False),
    ((.5651, .6312), 60., False),
    ((.5651, .620), 23., False),
])
def test_south_ramp_right_fence_runup(position, heading, allowed):
    assert camp_drive.south_ramp_runup_pose(position, heading) is allowed


async def test_first_fork_holds_left_until_clear_of_sign(monkeypatch):
    leg = routes.build_demo_route()[0]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.463, .911), 328.)
    car.speed = 52.
    car.update_timing(.14, .012)
    car.measure = AsyncMock(return_value="20+")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, (), 3, False, 5)
    aim, speed = car.keys.await_args.args
    assert -45. < aim < -32.
    assert speed == 23.


@pytest.mark.parametrize(("x", "advance", "max_aim"), [
    (.517, 0., 81.), (.524, .002, 50.), (.530, .005, 18.), (.536, .003, 10.),
])
async def test_south_curve_consumes_passed_guides_before_next_frame(monkeypatch, x, advance, max_aim):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, (x, .637), 78.)
    car.speed = 18.
    car.advance = advance
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("steering"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="steering"):
        await camp_drive.drive_leg(car, leg, (), 8, True, 5)
    car.measure.assert_awaited_once()
    aim, speed = car.keys.await_args.args
    assert 0. <= aim <= max_aim and speed <= 12.
    assert car.waypoint[1] < leg.points.index(routes.CAMP_SOUTH_RAMP_CREST)


async def test_south_ramp_wide_entry_uses_stopped_map_and_backs_past_rubble(monkeypatch):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.561, .638), 23.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock(side_effect=lambda: setattr(car, "position", (.573, .636)))
    car.keys = AsyncMock(side_effect=RuntimeError("rejoined"))
    positions = iter([(.568, .648), (.564, .661)])
    reverse = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", next(positions)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), 14, True, 2)
    assert [call.kwargs["stop_at"] for call in reverse.await_args_list] == [.663, .663]
    aim, speed = car.keys.await_args.args
    assert -44. <= aim < -35. and speed <= 12.


async def test_south_ramp_partial_retreat_keeps_the_original_stop(monkeypatch):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, (.5651, .6312), 23.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("rejoined"))
    positions = iter([(.562, .640), (.559, .645)])
    reverse = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", next(positions)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), 14, True, 2)
    assert [call.kwargs["stop_at"] for call in reverse.await_args_list] == pytest.approx([.6462, .6462])


@pytest.mark.parametrize("retreat,heading,low,high", [
    ((.522, .647), 59., 55., 60.),
    ((.520, .652), 29., 55., 60.),
    ((.529, .637), 41., 35., 40.),
    ((.536, .642), 23., 17., 21.),
])
async def test_south_ramp_turns_from_the_measured_retreat_west_of_rubble(
        monkeypatch, retreat, heading, low, high):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.541, .630), 39.)
    clock = 0.

    async def tick(_):
        nonlocal clock
        clock += 4. if car.position == (.541, .630) else .1

    async def reverse(*args, **kwargs):
        car.position, car.heading = retreat, heading
        return 1, 1

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", tick)
    adjust = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive, "reverse_past_obstacle", adjust)
    car.measure, car.relocalize = AsyncMock(return_value="zero"), AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("rejoined"))
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), 14, True, 5)
    adjust.assert_awaited_once()
    aim, _ = car.keys.await_args.args
    assert low <= aim <= high


async def test_south_ramp_two_collisions_do_not_count_four_reverse_attempts_as_impacts(monkeypatch):
    # 123305c3: wall at y=.658, .024 of clear lane behind the second impact.
    leg = routes.build_demo_route()[-1]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=SimpleNamespace(held=set())))
    elapsed = 0.
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    car = camp_drive.CampCar(game, None, (.541, .630), 20.)
    car.relocalize = AsyncMock()
    intervals = iter([4., .1, 4., .1])
    stops = iter([((.541, .630), 23.), ((.541, .630), 23.), ((.536, .642), 23.), ((.538, .658), 356.)])
    aims = []

    async def measure(**_kwargs):
        nonlocal elapsed
        elapsed += next(intervals)
        return "zero"

    async def reverse(*_args, **_kwargs):
        car.position, car.heading = next(stops)

    async def forward(aim, *_args, **_kwargs):
        aims.append(aim)
        if len(aims) == 2:
            raise RuntimeError("rejoined")
        car.position, car.heading = (.536, .633), 354.
        return 1

    retry = AsyncMock(side_effect=reverse)
    monkeypatch.setattr(camp_drive, "back_to_clearance", retry)
    car.measure, car.keys = measure, forward
    with pytest.raises(RuntimeError, match="rejoined"):
        await camp_drive.drive_leg(car, leg, (), leg.points.index(routes.CAMP_SOUTH_RAMP_CREST), True, 5)
    assert 17. <= aims[0] <= 21. and 12. <= aims[1] <= 17.
    assert [call.kwargs["rock"] for call in retry.await_args_list] == [False, False, True, False]
    # The first three tries share a single goal on the flat dirt. Only
    # the second impact increases the ordinary clearance to .017.
    assert [call.kwargs["seconds"] for call in retry.await_args_list] == pytest.approx([2.7, 2.7, 3.5, 2.5])
    assert [call.kwargs["stop_at"] for call in retry.await_args_list] == pytest.approx(
        [.645] * 3 + [.633 + .017 * math.cos(math.radians(354.))])


@pytest.mark.parametrize(("index", "position", "heading", "low", "high"), [
    (7, (.480, .684), 356., 45., 60.),
    (7, (.481, .660), 11., 45., 55.),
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


@pytest.mark.parametrize("number", [13, 14, 15])
async def test_reversing_off_road_keeps_the_parked_anchor(monkeypatch, number):
    _, _, w, h = camp_drive.METER
    _, _, mw, mh = camp_drive.MINIMAP
    tiles = {"map": np.zeros((mh, mw, 3), np.uint8), "speed": np.zeros((h, w, 3), np.uint8)}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.get)))
    leg = routes.build_demo_route()[number-1]
    car = camp_drive.CampCar(None, source, leg.points[-2], 270.)
    car.waypoint = leg, len(leg.points)-1
    road = Mock(return_value=(car.position[0] - .02, car.position[1]))
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", road)
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 0)
    await car.measure(reverse=True)
    road.assert_not_called()
    assert car.position == leg.points[-2]
    await car.measure()
    road.assert_called_once()


async def test_bridge_road_match_stays_near_the_measured_bridge_stop(monkeypatch):
    mini = load_template(Path(__file__).parent / "fixtures/overworld_v2/camp_bridge_icons.png")
    _, _, width, height = camp_drive.METER
    tiles = {"map": mini, "speed": np.zeros((height, width, 3), np.uint8)}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.get)))
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 0)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(held=set())))
    car = camp_drive.CampCar(game, source, (.857, .314), 159.)
    car.waypoint = (routes.build_demo_route()[8], 3)
    await car.measure()
    # The old rim-centred crop pulled the car south to (.852, .330).
    road = camp_drive.vehicle_minimap_fix(car.pixels, car.position, radius=.06,
                                           allow_low_contrast=True, camp=True)
    assert road == pytest.approx(routes.CAMP_NORTHEAST_BRIDGE_STOP, abs=.005)
    assert car.position == pytest.approx((.857, .314), abs=.004)


@pytest.mark.parametrize("mark", [None, (203, 131), (146, 197)])
def test_west_ridge_road_registration_matches_parked_map(mark):
    frame = np.zeros((260, 266, 3), np.uint8)
    frame[64:256, 74:266] = load_template(
        Path(__file__).parent / "fixtures/overworld_v2/west_ridge_parked.png"
    )
    if mark:
        cv2.drawMarker(frame, mark, (226, 226, 226), cv2.MARKER_DIAMOND, 19, 2)
    # The world map was read while stopped at the same rock on leg 3.
    fix = camp_drive.vehicle_minimap_fix(frame, (.070, .681), radius=.06, allow_low_contrast=True, camp=True)
    assert fix == pytest.approx((.083, .682), abs=.005)


@pytest.mark.parametrize("point, heading", [
    ((.6527, .4502), 284.6), ((.6527, .4498), 283.3), ((.6531, .4455), 280.5),
])
async def test_northeast_exit_holds_the_lane_axis_across_recorded_offsets(monkeypatch, point, heading):
    leg = routes.build_demo_route()[14]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("depart"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="depart"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    aim, speed = car.keys.await_args.args
    assert aim == pytest.approx(285.255, abs=.01)
    assert speed <= 19. and not car.keys.await_args.kwargs["reverse"]


def test_lane_projection_and_gradual_correction_after_post():
    lane = camp_drive.BAY_LANES[routes.CAMP_NORTHEAST_BAY]
    aim, remaining, lateral, yaw, projected = lane.departure((.6527, .4502), 297.9)
    assert remaining > .045 and -.006 < lateral < -.005
    assert yaw == pytest.approx(12.645, abs=.01) and projected > .005
    assert aim == lane.axis
    assert lane.departure((.588, .433), lane.axis)[0] > aim
    south = camp_drive.BAY_LANES[routes.CAMP_SOUTHEAST_BAY]
    assert -16. < south.departure((.619, .627), 0.)[0] < -8.
    assert not camp_drive.south_ramp_runup_pose((.547, .635), 345.)


async def test_post_recovery_measures_longitudinal_clearance_before_rejoining(monkeypatch):
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None))
    car = camp_drive.CampCar(game, None, (.618, .432), 270.)
    samples = iter([(.619, .432), (.619, .452), (.645, .439)])
    headings = []

    async def reverse(car, heading, axis, *, stop_at, seconds, rock):
        assert not rock
        assert axis == 0 and stop_at > car.position[0]
        headings.append(heading)
        car.position = next(samples)

    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    assert await camp_drive.reverse_past_obstacle(car, (.606, .428), 1, 5, 1) == (3, 3)
    assert headings[0] == headings[2] == 270. and headings[1] < 270.


async def test_partial_retreat_does_not_move_clearance_goal(monkeypatch):
    car = SimpleNamespace(position=(.127, .170), heading=39., game=SimpleNamespace(ctx=SimpleNamespace(log=Mock())))
    samples = iter([(.125, .173), (.119, .180)])
    stops = []

    async def reverse(car, heading, axis, *, stop_at, seconds, rock):
        assert not rock
        stops.append(stop_at)
        car.position = next(samples)

    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    assert await camp_drive.reverse_past_obstacle(car, (.175, .153), 1, 5, 1) == (2, 2)
    assert stops[0] == stops[1]


@pytest.mark.parametrize("leg_number", range(12, 18))
async def test_diagonal_skid_cannot_turn_reverse_guide_back_toward_obstacle(monkeypatch, leg_number):
    leg = routes.build_demo_route()[leg_number-1]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.500, .500), 35.)
    car.waypoint = leg, 1
    # The first stop is beyond the Y guide but has only .003 of actual
    # clearance along the original heading. A second reverse is necessary.
    poses = iter([(.508, .509), (.501, .512)])

    async def reverse(car, heading, axis, *, stop_at, seconds, rock):
        assert axis == 1 and stop_at > car.position[1]
        car.position = next(poses)

    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    assert await camp_drive.reverse_past_obstacle(car, leg.points[1], 1, 5, 1) == (2, 2)


async def test_stationary_reverses_use_one_existing_attempt_to_rock(monkeypatch):
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.857, .280), 107.)
    samples = iter([(.857, .279), (.856, .280), (.857, .280), (.845, .284)])
    reverse = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", next(samples)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    assert await camp_drive.reverse_past_obstacle(car, (.860, .307), 2, 5, 1) == (5, 4)
    assert [c.kwargs["rock"] for c in reverse.await_args_list] == [False, False, True, False]


@pytest.mark.parametrize("reverse", [True, False])
async def test_short_recovery_cannot_finish_on_a_stationary_road_match(monkeypatch, reverse):
    # A fix .036 south used to count as .01008 of travel on the first
    # stationary frame, ending the reverse before the gear engaged.
    car = stalled_car()
    car.position, car.heading = (.553375, .621287), 357.99
    car.waypoint = routes.build_demo_route()[-1], 15
    car.game.browser.input.held = set()
    tiles = {key: np.zeros((h, w, 3), np.uint8)
             for key, (_, _, w, h) in (("map", camp_drive.MINIMAP), ("speed", camp_drive.METER))}
    car.driving_feedback = AsyncMock(return_value=(SimpleNamespace(tile=tiles.get), False))
    car.keys, car.relocalize = AsyncMock(), AsyncMock()
    road = Mock(return_value=(.553375, .657287))
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", road)
    monkeypatch.setattr(camp_drive, "cruiser_speed_band", lambda _: "zero")
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 0)
    now = 100.

    async def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", advance)
    car.reset_clock()
    if reverse:
        await camp_drive.back_to_clearance(car, car.heading, 1, stop_at=.631287, seconds=1.6)
        assert 1.6 <= now - 100. < 1.74
    else:
        # Test an ordinary road outside the south ramp odometry window.
        car.waypoint = routes.build_demo_route()[0], 2
        await camp_drive.pull_forward_from_reverse(car, 338., travel=.004, seconds=1., nudge=True)
        assert 1. <= now - 100. < 1.14
        assert all(call.args[1] == 6. for call in car.keys.await_args_list)
    assert car.position == (.553375, .621287) and car.travel == 0.
    road.assert_not_called()
    car.game.browser.input.release.assert_awaited_once()
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize("x,y,heading,direction", [
    (.540, .623, 0., 1),   # the west rubble in the second recorded drive
    (.553375, .621287, 357.99, -1),
])
async def test_south_ramp_steering_and_release_aim_between_broken_edges(monkeypatch, x, y, heading, direction):
    leg = routes.build_demo_route()[-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, (x, y), heading)
    car.measure = AsyncMock(return_value="1-9")
    car.keys = AsyncMock(side_effect=RuntimeError("command"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="command"):
        await camp_drive.drive_leg(car, leg, (), 15, True, 5)
    aim, _ = car.keys.await_args.args
    assert 5. < direction * aim < 25.
    assert camp_drive.wheel_release_turn(leg, 15, (x, y), heading) == direction * 20.
    assert camp_drive.south_ramp_lane_x(.603) == routes.CAMP_SOUTH_RAMP_CREST[0]


@pytest.mark.parametrize("last_y, passes", [(.646, True), (.642, False), (.633, False), (.623, False)])
async def test_17_15_pinned_right_wheel_changes_gear_but_keeps_original_clearance(monkeypatch, last_y, passes):
    leg = routes.build_demo_route()[-1]
    car = stalled_car()
    car.waypoint = leg, 15
    car.position, car.heading = (.553375, .621287), 357.99
    car.game.camp_drive_trace = []
    car.game.capture_evidence = AsyncMock(return_value="scene")
    car.game.last_parked_world_map = (0, None, object())
    parked = iter([(.553375, .623)] * 3 + [(.551, last_y)])

    async def reverse(*_args, **_kwargs):
        car.position = next(parked)

    async def nudge(_car, aim, *, travel, seconds, nudge):
        assert nudge and aim == pytest.approx(337.99)
        assert travel == .004 and seconds == 1.
        car.position, car.heading = (.552, .619), 350.

    retreat, release = AsyncMock(side_effect=reverse), AsyncMock(side_effect=nudge)
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", release)
    recovery = camp_drive.reverse_past_obstacle(car, leg.points[15], 1, 5, 1)
    if passes:
        assert await recovery == (5, 5)
    else:
        with pytest.raises(camp_drive.TaskError, match="未确认退够") as error:
            await recovery
        assert error.value.details["waypoint_index"] == 15
        assert error.value.details["map_pose"]["position"] == car.position
    assert [row["recovery"] for row in car.game.camp_drive_trace] == [
        "直倒", "转向倒车", "摆轮倒车", "换向前移", "转向倒车"]
    required = (.645 - .621287) / math.cos(math.radians(357.99))
    assert all(row["clearance"] == pytest.approx(required) for row in car.game.camp_drive_trace)
    assert len({c.kwargs["stop_at"] for c in retreat.await_args_list}) == 1
    assert retreat.await_args_list[-1].args[1] > 357.99
    release.assert_awaited_once()


@pytest.mark.parametrize("index,start,heading,partial,flat", [
    (15, (.543, .618), 3., (.543, .6285), (.543, .645)),
    (14, (.539773, .630324), 28.86, (.535886, .63809), (.532, .645)),
])
async def test_south_ramp_restarts_only_after_a_stopped_map_on_level_ground(
        monkeypatch, index, start, heading, partial, flat):
    leg = routes.build_demo_route()[-1]
    car = stalled_car()
    car.waypoint = leg, index
    car.position, car.heading = start, heading
    # The first real retreat met the ordinary .010 goal but W produced
    # zero speed there. At .645 the car crossed in the same direction.
    stops = iter([partial, flat])
    retreat = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", next(stops)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    assert await camp_drive.reverse_past_obstacle(car, leg.points[index], 1, 5, 1) == (2, 2)
    assert all(call.kwargs["stop_at"] == pytest.approx(.645) and call.args[1] == heading
               for call in retreat.await_args_list)


@pytest.mark.parametrize("point,heading", [
    ((.543, .618), 22.), ((.533, .618), 14.), ((.553, .618), 346.),
    ((.535, .630), 29.), ((.551, .630), 335.),
    ((.543, .602), 0.), ((.543, .648), 0.),
])
def test_south_ramp_does_not_extend_a_reverse_towards_the_verge(point, heading):
    assert camp_drive.south_ramp_retreat(point, heading) == 0.


@pytest.mark.parametrize("number,index,point,heading", [
    (17, 15, (.553375, .621287), 22.),  # projecting into the rubble
    (17, 15, (.562, .621), 358.),       # outside the lane
    (17, 15, (.540, .608), 0.),         # room to brake is gone
    (11, 2, (.796, .715), 269.),        # deck
    (9, 2, (.845, .281), 151.),         # bridge approach
    (13, 14, (.611, .641), 183.),       # reversing bay
])
def test_wheel_release_needs_room_on_the_same_road(number, index, point, heading):
    leg = routes.build_demo_route()[number-1]
    assert camp_drive.wheel_release_turn(leg, index, point, heading) is None


@pytest.mark.parametrize("point,heading", [
    ((.558, .621), 358.),  # moved sideways off the slab
    ((.548, .608), 358.),  # overshot the short forward limit
    ((.551, .621), 317.),  # unexpected turn
])
async def test_wheel_release_rechecks_the_lane_before_another_reverse(monkeypatch, point, heading):
    leg = routes.build_demo_route()[-1]
    car = stalled_car()
    car.position, car.heading = (.553375, .621287), 357.99
    car.waypoint = leg, 15
    car.game.capture_evidence = AsyncMock(return_value="scene")
    car.game.last_parked_world_map = (0, None, object())

    async def nudge(*_args, **_kwargs):
        car.position, car.heading = point, heading

    retreat = AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", nudge)
    with pytest.raises(camp_drive.TaskError, match="原车道") as error:
        await camp_drive.reverse_past_obstacle(car, leg.points[15], 1, 5, 1)
    assert retreat.await_count == 3
    assert error.value.details["map_pose"] == {"position": point, "heading": heading}


async def test_blocked_deck_alternates_reverse_steering_without_forward_throttle(monkeypatch):
    leg = routes.build_demo_route()[10]
    car = stalled_car()
    car.position, car.heading = (.796, .715), 269.
    car.waypoint = leg, 2
    car.game.capture_evidence = AsyncMock(return_value="scene")
    car.game.last_parked_world_map = (0, None, object())
    retreat, release = AsyncMock(), AsyncMock()
    monkeypatch.setattr(camp_drive, "back_to_clearance", retreat)
    monkeypatch.setattr(camp_drive, "pull_forward_from_reverse", release)
    with pytest.raises(camp_drive.TaskError, match="未确认退够"):
        await camp_drive.reverse_past_obstacle(car, leg.points[2], 1, 5, 1)
    release.assert_not_awaited()
    turns = [call.args[1] - car.heading for call in retreat.await_args_list]
    assert len(turns) == 5 and turns[0] == turns[2] == 0.
    assert turns[1] == -turns[3] == turns[4] and abs(turns[1]) >= 10.


@pytest.mark.parametrize("code", ["account_in_use", "no_video", "manual_control"])
async def test_pinned_wheel_nudge_releases_immediately_on_interruption(code):
    car = stalled_car()
    car.keys = AsyncMock()
    car.measure = AsyncMock(side_effect=camp_drive.TaskError(code, "stop"))
    car.relocalize = AsyncMock()
    with pytest.raises(camp_drive.TaskError) as error:
        await camp_drive.pull_forward_from_reverse(car, 338., travel=.004, seconds=1., nudge=True)
    assert error.value.code == code
    car.keys.assert_awaited_once_with(338., 6.)
    car.game.browser.input.release.assert_awaited_once()
    car.relocalize.assert_not_awaited()


def test_east_bank_does_not_straighten_onto_the_north_verge_early():
    axis = camp_drive.SOUTHEAST_BRIDGE_AXIS
    high = (.865, .692)
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course(high), axis) == pytest.approx(-42.)
    course = [camp_drive.southeast_bridge_course(p) % 360. for p in
              ((.866, .686), (.857, .699), (.850, .705), (.842, .708))]
    assert 225. < course[0] < 230. < course[1] < 238. < course[2] < 247. < course[3] < 252.
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course(high, reverse=True), axis) == pytest.approx(20.)
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course((.838, .700)), axis) == pytest.approx(-20.)
    assert camp_drive.unsafe_bridge_entry((.838, .700), 250.)


@pytest.mark.parametrize("x,y,low,high", [
    (.105318, .181190, 0., 14.), (.101, .181, 18., 24.), (.104, .174, 10., 15.),
])
async def test_north_crates_start_keeps_wheels_left_of_the_drums(monkeypatch, x, y, low, high):
    leg = routes.build_demo_route()[3]
    car = camp_drive.CampCar(SimpleNamespace(), None, (x, y), 8.)
    car.measure = AsyncMock(return_value="zero")
    car.keys = AsyncMock(side_effect=RuntimeError("before the turn"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="before the turn"):
        await camp_drive.drive_leg(car, leg, (), 6, False, 5)
    aim, speed = car.keys.await_args.args
    assert low < aim < high and speed <= 15.


async def test_short_first_reverse_does_not_mask_two_stationary_attempts(monkeypatch):
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.492, .663), 55.)
    samples = iter([(.489, .665)] * 3 + [(.483, .669)])
    reverse = AsyncMock(side_effect=lambda *a, **kw: setattr(car, "position", next(samples)))
    monkeypatch.setattr(camp_drive, "back_to_clearance", reverse)
    assert await camp_drive.reverse_past_obstacle(car, (.493, .651), 1, 5, 1) == (4, 4)
    assert [call.kwargs["rock"] for call in reverse.await_args_list] == [False, False, False, True]
    assert len({call.kwargs["stop_at"] for call in reverse.await_args_list}) == 1


@pytest.mark.parametrize("motion", [2, 6])
async def test_rock_stops_steering_as_soon_as_car_moves(monkeypatch, motion):
    ctl = AsyncMock()
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.857, .280), 107.)
    car.relocalize = AsyncMock()
    car.keys = AsyncMock()

    async def measure(*, reverse):
        assert reverse
        if car.keys.await_count == 1:
            car.speed = 1.  # one flickering digit must not cancel the wheel sweep
        if car.keys.await_count == motion:
            car.speed = 2.
        if car.keys.await_count == 7:
            car.position = (.845, .284)

    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    await camp_drive.back_to_clearance(car, 107., 0, stop_at=.847, rock=True)
    assert [c.args[0] for c in car.keys.await_args_list] == [137.] * min(3, motion) + [77.] * max(0, motion-3) + [107.] * (7-motion)
    ctl.release.assert_awaited_once()
    car.relocalize.assert_awaited_once()


@pytest.mark.parametrize("number,index,position,heading", [
    (4, 12, (.498, .093), 88.),
    (13, 14, (.613, .654), 355.), (10, 1, (.915, .475), 178.),
])
async def test_approach_stop_reuses_six_seconds_for_one_stationary_map(monkeypatch, number, index, position, heading):
    leg = routes.build_demo_route()[number-1]
    frame = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda *_: None),
                           capture_evidence=AsyncMock(return_value="scene"), last_parked_world_map=(0, None, frame),
                           patrol_map_relocalizations=0, camp_waits=[])
    car = camp_drive.CampCar(game, None, leg.points[index], heading)
    lookup = AsyncMock(return_value=(position, heading))
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", lookup)
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock(return_value=frame))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    await car.wait_at_stop(leg, index)
    lookup.assert_awaited_once()
    stop, = game.camp_waits
    assert stop["map_pose"]["position"] == car.position == position
    if number == 13:
        assert stop["exit"]["aim"] < stop["exit"]["axis"] == 0.
    assert camp_drive.asyncio.sleep.await_args.args[0] == pytest.approx(6., abs=.1)


@pytest.mark.parametrize(("number", "index", "point", "heading", "maximum"), [
    (4, 13, (.508, .088), 95., 20.),
    (4, 14, (.550, .092), 104., 16.),
    (4, 15, (.570, .092), 141., 16.),
    (5, 1, (.592, .117), 175., 16.),
    (5, 2, (.590, .146), 220., 16.),
])
async def test_north_descent_slows_before_the_hairpin(monkeypatch, number, index, point, heading, maximum):
    legs = routes.build_demo_route()
    leg = legs[number-1]
    car = camp_drive.CampCar(SimpleNamespace(), None, point, heading)
    car.measure = AsyncMock(return_value="10-19")
    car.keys = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="captured"):
        await camp_drive.drive_leg(car, leg, legs[number].points[1:4], index, False, 5)
    assert car.keys.await_args.args[1] <= maximum


async def test_slow_camp_feedback_coasts_instead_of_repeating_the_same_turn(monkeypatch):
    now = 100.
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now))
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove))
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.157, .268), 208.)
    car.speed = 17.
    await car.keys(184., 21.)
    assert held == {"a", "w"}
    now += .58
    car.update_timing(.58, .18)
    now += .82
    await car.keys(161., 21.)
    assert held == set()
    now += .1
    car.speed = 41.
    await car.keys(165., 21.)
    assert held == {"Space"}
    now += .6
    car.speed = 10.
    await car.keys(236., 21.)
    assert held == {"d", "w"}
    car.reset_clock()
    await car.keys(236., 21., reverse=True)
    assert held == {"a", "s"}


async def test_clear_camp_feedback_keeps_normal_straightaway_speed(monkeypatch):
    now = 100.
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: now))
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove))
    car = camp_drive.CampCar(SimpleNamespace(browser=SimpleNamespace(input=ctl)), None, (.145, .345), 180.)
    car.speed = 25.
    car.update_timing(.15, .04)
    await car.keys(180., 37.)
    assert held == {"w"}
    car.update_timing(.52, .21)
    await car.keys(180., 37.)
    assert "w" not in held
    for _ in range(20):
        now += .14
        car.update_timing(.14, .04)
    await car.keys(180., 37.)
    assert held == {"w"}


@pytest.mark.parametrize(("pose", "heading"), [
    ((.812, .708), 249.),   # 364e: already on deck at 20° oblique angle toward south curb
    ((.836, .704), 249.),   # 471c: too far north on immediate east apron
    ((.820, .721), 246.),   # on deck beside south edge, angled south
    ((.813, .720), 246.),   # on deck beside south edge, angled south
    (routes.SOUTHEAST_BRIDGE_ENTRY, 225.),  # at lip angled 44° south
])
async def test_southeast_bridge_rejects_oblique_on_deck_entry_and_364e_pose(monkeypatch, pose, heading):
    assert camp_drive.unsafe_bridge_entry(pose, heading)
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None))
    car = camp_drive.CampCar(game, None, pose, heading)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(side_effect=RuntimeError("realigned"))

    async def returned(car, used, limit):
        car.position, car.heading = (.848, .715), 269.
        return used + 1

    reposition = AsyncMock(side_effect=returned)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "back_to_east_apron", reposition)
    with pytest.raises(RuntimeError, match="realigned"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    reposition.assert_awaited_once_with(car, 0, 5)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(("leg_num", "wp_idx", "start", "heading"), [
    (11, 1, (.836, .714), 256.),
    (11, 2, (.806, .710), 256.),
    (11, 3, (.768, .715), 265.),
    (11, 4, (.704, .716), 268.),
    (10, 7, (.875, .685), 235.),
    (10, 8, (.855, .702), 255.),
    (9, 2, (.845, .280), 155.),
    (9, 3, (.865, .320), 155.),
    (9, 4, (.880, .360), 155.),
    (9, 5, (.895, .400), 155.),
])
async def test_narrow_bridges_and_east_bank_stay_anchored_against_biased_minimap_fix(
    monkeypatch, leg_num, wp_idx, start, heading, reverse
):
    _, _, w, h = camp_drive.METER
    _, _, mw, mh = camp_drive.MINIMAP
    tiles = {"map": np.zeros((mh, mw, 3), np.uint8), "speed": np.zeros((h, w, 3), np.uint8)}
    source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=tiles.get)))
    leg = routes.build_demo_route()[leg_num - 1]
    car = camp_drive.CampCar(
        SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None),
                        browser=SimpleNamespace(input=SimpleNamespace(held=set()))),
        source, start, heading,
    )
    car.waypoint = (leg, wp_idx)
    car.speed = 11.
    car.gray = np.zeros((176, 176), np.uint8)
    car.last_road = -10.
    car.previous = time.monotonic() - .15
    road = Mock(return_value=(start[0], start[1] - .020))
    monkeypatch.setattr(camp_drive, "vehicle_minimap_fix", road)
    monkeypatch.setattr(camp_drive, "vehicle_minimap_step", Mock(side_effect=AssertionError("anchored")))
    monkeypatch.setattr(camp_drive, "dashboard_kmh", lambda *_: 11)
    monkeypatch.setattr(camp_drive, "arrow", lambda *_, **__: math.radians(heading))
    await car.measure(reverse=reverse)
    road.assert_not_called()
    if leg_num == 11 and wp_idx == 2 and not reverse:
        # Heading 256° moves south (y increases), never drifting north toward 0.701.
        assert car.position[0] < start[0] and car.position[1] > start[1]


async def test_southeast_bridge_course_pulls_off_south_curb_and_keys_tighten_bridge_deadband():
    axis = camp_drive.SOUTHEAST_BRIDGE_AXIS
    # Approaching south curb (y=.720..723) commands positive (northward) trim.
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course((.790, .720)), axis) > 5.
    assert routes.angle_diff_deg(camp_drive.southeast_bridge_course((.790, .723)), axis) > 9.
    controls = SimpleNamespace(held=set(), key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls))
    legs = routes.build_demo_route()
    # 3° heading error triggers steering on narrow bridges (2.5° deadband) and never slams Space.
    for leg_idx, wp_idx, heading, aim in [
        (10, 2, 266., 269.),   # SE bridge
        (8, 3, 152., 155.),    # NE bridge deck
    ]:
        controls.held.clear()
        controls.key_down.reset_mock()
        controls.key_up.reset_mock()
        car = camp_drive.CampCar(game, None, legs[leg_idx].points[wp_idx], heading)
        car.waypoint = (legs[leg_idx], wp_idx)
        car.speed = 22.
        await car.keys(aim, 10.)
        pressed = [call.args[0] for call in controls.key_down.await_args_list]
        assert "d" in pressed and "Space" not in pressed


async def test_southeast_mid_stop_triggers_by_along_bridge_station_even_with_lateral_offset(monkeypatch):
    leg = routes.build_demo_route()[10]
    target = leg.points[2]
    assert camp_drive.at_southeast_stop((.763, .701), target)
    assert camp_drive.at_southeast_stop((.765, .724), target)
    assert not camp_drive.at_southeast_stop((.790, .715), target)
    assert not camp_drive.at_southeast_stop((.765, .745), target)
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda *_: None))
    car = camp_drive.CampCar(game, None, (.763, .701), 258.)
    car.measure = AsyncMock(return_value="10-19")
    car.wait_at_stop = AsyncMock(side_effect=RuntimeError("stopped_at_11_2"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="stopped_at_11_2"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    car.wait_at_stop.assert_awaited_once()


async def test_southeast_west_end_blocked_uses_exit_realign_instead_of_reversing_to_east_bank(monkeypatch):
    leg = routes.build_demo_route()[10]
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), last_parked_world_map=(0., 0., "map"),
                           capture_evidence=AsyncMock(side_effect=["stop.png", "map.png"]))
    car = camp_drive.CampCar(game, None, (.7153, .7272), 268.)
    car.measure = AsyncMock(return_value="zero")
    car.relocalize = AsyncMock()
    elapsed = 0.
    monkeypatch.setattr(camp_drive, "time", SimpleNamespace(monotonic=lambda: elapsed, time=time.time))

    async def stall_sleep(_sec):
        nonlocal elapsed
        elapsed += 4.5

    realign = AsyncMock(side_effect=RuntimeError("used_exit_realign"))
    monkeypatch.setattr(camp_drive.asyncio, "sleep", stall_sleep)
    monkeypatch.setattr(camp_drive, "realign_southeast_exit", realign)
    monkeypatch.setattr(camp_drive, "back_to_east_apron", AsyncMock(side_effect=AssertionError("must not back to east bank")))
    with pytest.raises(RuntimeError, match="used_exit_realign"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    realign.assert_awaited_once()


async def test_back_to_east_apron_stops_early_when_high_centered_on_curb(monkeypatch):
    held = set()
    ctl = SimpleNamespace(held=held, key_down=AsyncMock(side_effect=held.add), key_up=AsyncMock(side_effect=held.remove),
                          release=AsyncMock(side_effect=held.clear))
    stuck = ((.790, .727), 268.)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=ctl),
                           patrol_map_relocalizations=0, last_parked_world_map=(None, stuck[0], "stuck map"),
                           capture_evidence=AsyncMock(side_effect=["scene.png", "map.png"]))
    car = camp_drive.CampCar(game, None, *stuck)
    async def measure(*, reverse):
        assert reverse
        car.position = (.855, .727)
    car.measure = measure
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(camp_drive, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(camp_drive, "vehicle_map_fix", AsyncMock(return_value=stuck))
    with pytest.raises(camp_drive.TaskError, match="未确认倒回东岸"):
        await camp_drive.back_to_east_apron(car, 0, 5)
    assert game.patrol_map_relocalizations == 2
    assert sum("东南桥口调位" in c.args[0] for c in game.ctx.log.call_args_list) == 2


async def test_southeast_rechecks_drift_before_recording_entry(monkeypatch):
    leg = routes.build_demo_route()[10]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, (.841, .714), 270.)
    poses = iter([(.841, .714), (.824, .707)])

    async def measure(**_):
        car.position = next(poses)
        return "10-19"

    car.measure = measure
    car.relocalize = AsyncMock()
    car.keys = AsyncMock(return_value=1)
    recover = AsyncMock(side_effect=RuntimeError("return to apron"))
    monkeypatch.setattr(camp_drive, "back_to_east_apron", recover)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="return to apron"):
        await camp_drive.drive_leg(car, leg, (), 1, False, 5)
    assert car.relocalize.await_count == 2 and car.waypoint == (leg, 1)
    car.keys.assert_not_awaited()


async def test_southeast_parked_stop_off_deck_on_west_half_never_reverses_to_east(monkeypatch):
    leg = routes.build_demo_route()[10]
    car = camp_drive.CampCar(SimpleNamespace(ctx=SimpleNamespace(log=Mock())), None, leg.points[2], 270.)
    car.measure = AsyncMock(return_value="zero")

    async def stop(*args, **kwargs):
        car.position = (.744, .727)
        raise camp_drive.TaskError("overworld_v2_bridge_off_deck", "停车地图")

    car.wait_at_stop = stop
    recover = AsyncMock(side_effect=RuntimeError("west"))
    monkeypatch.setattr(camp_drive, "realign_southeast_exit", recover)
    monkeypatch.setattr(camp_drive.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="west"):
        await camp_drive.drive_leg(car, leg, (), 2, False, 5)
    recover.assert_awaited_once_with(car, leg, 2, 0, 5)
