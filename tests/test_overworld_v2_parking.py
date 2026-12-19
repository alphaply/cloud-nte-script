import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.overworld.overworld_patrol import arrow_mask
from cloud_nte.game.modules.overworld_v2 import parking
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize(("bands", "expected"), [
    (["unknown", "zero", "zero"], "zero"),
    (["zero", "1-9"], "moving"),
    (["unknown"] * 6, "unknown"),
])
async def test_parking_uses_fresh_hud_after_closing_map(monkeypatch, bands, expected):
    from cloud_nte.game.modules.overworld_v2 import south_gate
    game = SimpleNamespace(frame=AsyncMock(side_effect=bands))
    monkeypatch.setattr(south_gate, "reference", lambda frame: frame)
    monkeypatch.setattr(south_gate, "cruiser_speed_band", lambda frame: frame)
    monkeypatch.setattr(south_gate.asyncio, "sleep", AsyncMock())
    assert await south_gate._parking_hud_after_map(game) == (bands[-1], expected)
    assert all(call.kwargs == {"fresh": True} for call in game.frame.await_args_list)
    if expected == "zero":
        assert [c.args[0] for c in south_gate.asyncio.sleep.await_args_list] == [.24, .12]


def test_red_box_and_heading_are_separate_parking_requirements():
    assert parking.parked(parking.TARGET, 359.)
    assert parking.parked(parking.TARGET, 5.)
    assert parking.parked(parking.TARGET, 355.)
    assert not parking.parked(parking.TARGET, 5.01)
    assert not parking.parked(parking.TARGET, 354.99)
    assert parking.parked((.502, .913), 0.)
    assert not parking.parked((.511, .959), 0.)
    assert not parking.parked((.5143, .78513), 3.18)
    left, right, top, bottom = parking.PARKING_BOUNDS
    assert parking.parked((left, top), 5.)
    assert parking.parked((right, bottom), 355.)
    assert not parking.parked((left - .0001, top), 0.)


def test_runup_needs_a_clear_line_all_the_way_to_the_target():
    x, y = parking.RUNUP
    assert parking.aligned_runup((x, y), 359.)
    assert not parking.aligned_runup((x + .003, y), 2.)
    assert not parking.aligned_runup((x + .011, y), 0.)
    assert not parking.aligned_runup((x, y - .014), 0.)
    assert parking.parking_move((x, .96), 359.9, 900.)[1] == 0


@pytest.mark.parametrize(("point", "yaw", "runup"), [
    ((.511, .959), 343., False),
    ((.48129, .90785), 335.7, False),  # Round 140 stopped beyond the turn.
    ((.526, .927), 336., False),
    ((.546099, 1.05401), 337.14, True),  # Its initial diagonal gate approach.
    ((.53597, 1.012), 341.56, True),
    ((.501, 1.040), 0., True),  # Already parallel, but in the wrong lane.
])
def test_manoeuvres_reach_the_requested_pose_in_vehicle_model(point, yaw, runup):
    arrived = parking.aligned_runup if runup else parking._parking_estimate_ready
    for _ in range(20):
        if arrived(point, yaw):
            break
        step, turn = parking.parking_move(point, yaw, 900., runup=runup)
        delta = turn * 900 * step
        mid = math.radians(yaw + delta / 2)
        point = point[0] + step * math.sin(mid), point[1] - step * math.cos(mid)
        yaw = (yaw + delta) % 360.
    assert arrived(point, yaw)


async def test_parking_tracks_multiple_pulses_before_single_final_map_verification(monkeypatch):
    x, y = parking.TARGET
    start = ((x, y + .030), 0.)
    target = ((x + .001, y), 359.)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None),
                           gate_heading_bias=-24., gate_map_phase="driving")
    last_map_frame = object()

    async def read_map(game):
        assert game.gate_map_phase == "final" and brake.await_count == 3
        game.last_parked_world_map = (0., target[0], last_map_frame)
        return target

    fix = AsyncMock(side_effect=read_map)
    brake = AsyncMock()
    samples = AsyncMock(side_effect=[(object(), 24., None) for _ in range(5)])
    monkeypatch.setattr(parking, "vehicle_map_fix", fix)
    monkeypatch.setattr(parking, "_brake_to_rest", brake)
    monkeypatch.setattr(parking, "_parked_minimap", samples)
    monkeypatch.setattr(parking, "_checkpoint_motion", Mock(return_value=(0., -.010)))

    point, yaw, moves = await parking.align_parking(game, tracked_pose=start)

    assert (point, yaw) == target
    assert [move["position_source"] for move in moves] == ["minimap"] * 3
    assert all(move["steer"] is None and move["end_heading"] == 0. for move in moves)
    assert brake.await_count == 3
    fix.assert_awaited_once_with(game)
    assert samples.await_args.args == (game,)
    assert game.gate_map_phase == "driving"
    assert game.last_parked_world_map[2] is last_map_frame


async def test_parking_preserves_failed_final_map_without_moving_or_reopening(monkeypatch):
    x, y = parking.TARGET
    start = ((x, y + .030), 0.)
    miss = ((x, .78513), 0.)
    map_frame = object()
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None),
                           gate_map_phase="driving", capture_evidence=AsyncMock(return_value="final_map.png"))

    async def read_map(game):
        assert game.gate_map_phase == "final"
        game.last_parked_world_map = (0., miss[0], map_frame)
        return miss

    fix = AsyncMock(side_effect=read_map)
    abort = AsyncMock(side_effect=TaskError("parking_offset", "地图未确认达标"))
    monkeypatch.setattr(parking, "vehicle_map_fix", fix)
    monkeypatch.setattr(parking, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(return_value=(object(), 0., None)))
    monkeypatch.setattr(parking, "_checkpoint_motion", Mock(return_value=(0., -.030)))
    monkeypatch.setattr(parking, "safe_abort", abort)

    with pytest.raises(TaskError, match="地图未确认达标"):
        await parking.align_parking(game, tracked_pose=start)

    fix.assert_awaited_once_with(game)
    game.browser.input.hold.assert_awaited_once()
    assert game.capture_evidence.await_args.kwargs["frame"] is map_frame
    assert abort.await_args.kwargs["state"]["map_evidence"] == "final_map.png"
    assert not abort.await_args.kwargs.get("capture_map")
    assert game.gate_map_phase == "driving"


async def test_parking_confirms_stop_on_map_when_minimap_motion_is_unavailable(monkeypatch):
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None))
    x, y = parking.TARGET
    fix = AsyncMock(return_value=(parking.TARGET, parking.HEADING))
    motion = Mock(return_value=None)
    abort = AsyncMock(side_effect=TaskError("parking_offset", "车辆位置无法连续确认"))
    monkeypatch.setattr(parking, "vehicle_map_fix", fix)
    monkeypatch.setattr(parking, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(return_value=(object(), 0., None)))
    monkeypatch.setattr(parking, "_checkpoint_motion", motion)
    monkeypatch.setattr(parking, "safe_abort", abort)

    point, heading, moves = await parking.align_parking(game, tracked_pose=((x, y + .028), 0.))
    assert (point, heading) == (parking.TARGET, parking.HEADING)
    fix.assert_awaited_once_with(game)
    game.browser.input.hold.assert_awaited_once()
    assert motion.called
    abort.assert_not_awaited()
    assert moves[-1]["position_source"] == "alignment_map"


async def test_parking_raises_throttle_duration_when_the_first_pulse_does_not_move(monkeypatch):
    x, y = parking.TARGET
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None))
    monkeypatch.setattr(parking, "vehicle_map_fix", AsyncMock(return_value=(parking.TARGET, 0.)))
    monkeypatch.setattr(parking, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(return_value=(object(), 0., None)))
    monkeypatch.setattr(parking, "_checkpoint_motion", Mock(side_effect=[(0., 0.), (0., -.010)]))

    await parking.align_parking(game, tracked_pose=((x, y + .010), 0.))

    _, first = game.browser.input.hold.await_args_list[0].args
    _, second = game.browser.input.hold.await_args_list[1].args
    assert second >= first + .19


async def test_parking_leaves_final_map_phase_after_map_error(monkeypatch):
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None),
                           gate_map_phase="driving")
    fix = AsyncMock(side_effect=TaskError("map_unknown", "大地图定位失败"))
    monkeypatch.setattr(parking, "vehicle_map_fix", fix)
    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(return_value=(object(), 0., None)))

    with pytest.raises(TaskError, match="大地图定位失败"):
        await parking.align_parking(game, tracked_pose=(parking.TARGET, 0.))

    fix.assert_awaited_once_with(game)
    assert game.gate_map_phase == "driving"
    game.browser.input.hold.assert_not_awaited()


def test_parking_accepts_matching_landmark_translation_when_optical_flow_is_missing(monkeypatch):
    x, y = parking.TARGET
    start = (x, y + .026)
    before = object(), 24., ("gate", (.519, .952))
    after = object(), 25., ("gate", (.519, .941))
    monkeypatch.setattr(parking, "_checkpoint_motion", Mock(return_value=None))

    position, heading = parking._parking_pose_from_minimap(before, after, start, 0., -24., .012)

    assert position == pytest.approx((x, y + .015))
    assert heading == 1.
    assert parking._parking_pose_from_minimap(before, after, start, 0., -24., -.012) is None


def test_parking_uses_absolute_full_gate_reading_to_correct_prior_drift(monkeypatch):
    x, y = parking.TARGET
    before = object(), 24., (parking.SOUTH_GATE_LANDMARK, (x, y + .011))
    after = object(), 25., (parking.SOUTH_GATE_LANDMARK, (x, y + .003))
    flow = Mock(return_value=(0., .020))
    monkeypatch.setattr(parking, "_checkpoint_motion", flow)

    position, heading = parking._parking_pose_from_minimap(before, after, (x, y + .020), 0., -24., .008)

    assert position == (x, y + .003)
    assert heading == 1.
    flow.assert_not_called()


async def test_parking_minimap_requires_a_fresh_zero_speed_frame(monkeypatch):
    pixels = [np.full((64, 64, 3), value, np.uint8) for value in (0, 1)]
    game = SimpleNamespace(frame=AsyncMock(side_effect=pixels))
    monkeypatch.setattr(parking, "reference", lambda frame: frame)
    monkeypatch.setattr(parking, "stopped_police_meter", Mock(side_effect=(False, True)))
    observe = Mock(return_value=(pixels[1], .4, None))
    monkeypatch.setattr(parking, "_parking_minimap", observe)

    frame, heading, _ = await parking._parked_minimap(game)

    assert frame is pixels[1]
    assert heading == pytest.approx(.4)
    assert game.frame.await_count == 2
    observe.assert_called_once_with(pixels[1])
    assert parking._parking_heading(.4, -4.) == pytest.approx(.4)


async def test_confirmed_round_146_parks_without_throttle_or_brake(monkeypatch):
    target = (0.5199460896883866, 0.9260205540122255), 3.0127875041833403
    small = (0.5194954954954956, 0.9244711711711713)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), gate_map_phase="driving")
    brake = AsyncMock()
    final = AsyncMock(return_value=target)
    sample = AsyncMock(return_value=(object(), 7.242, (parking.SOUTH_GATE_LANDMARK, small)))
    monkeypatch.setattr(parking, "_brake_to_rest", brake)
    monkeypatch.setattr(parking, "vehicle_map_fix", final)
    monkeypatch.setattr(parking, "_parked_minimap", sample)

    assert await parking.align_parking(game, tracked_pose=(small, 7.242)) == (*target, [])

    sample.assert_awaited_once_with(game)
    final.assert_awaited_once_with(game)
    brake.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("moves", [True, False])
async def test_final_map_reanchors_short_correction_before_optional_recheck(monkeypatch, moves):
    x, y = parking.TARGET
    initial_fix = (x, y), 8.
    final_fix = (x, y - .002), 3.
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None),
                           gate_map_phase="driving", capture_evidence=AsyncMock(return_value="first_final.png"))
    phases = []

    async def read_map(game):
        phases.append(game.gate_map_phase)
        if phases == ["final"]:
            game.last_parked_world_map = (0., initial_fix[0], object())
            return initial_fix
        assert moves and phases == ["final", "final_verify"]
        return final_fix

    async def read_minimap(game, pixels=None):
        heading = 4. if len(phases) == 1 and moves and game.browser.input.hold.await_count else 9.
        return object(), heading if phases else 3., None

    monkeypatch.setattr(parking, "vehicle_map_fix", read_map)
    monkeypatch.setattr(parking, "_parked_minimap", read_minimap)
    monkeypatch.setattr(parking, "_brake_to_rest", AsyncMock())
    monkeypatch.setattr(parking, "parking_move", Mock(return_value=(.002, -1)))
    monkeypatch.setattr(parking, "_checkpoint_motion", Mock(return_value=(0., -.002 if moves else 0.)))
    abort = AsyncMock(side_effect=TaskError("parking_offset", "车辆没有完成修正"))
    monkeypatch.setattr(parking, "safe_abort", abort)

    if moves:
        point, heading, trace = await parking.align_parking(game, tracked_pose=(parking.TARGET, 3.))
        assert (point, heading) == final_fix
        assert len(trace) == 1 and trace[0]["after_map_correction"]
        assert trace[0]["end_heading"] == 3.
        assert phases == ["final", "final_verify"]
        game.browser.input.hold.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="车辆没有完成修正"):
            await parking.align_parking(game, tracked_pose=(parking.TARGET, 3.))
        assert phases == ["final"]
        assert game.browser.input.hold.await_count == 4
        assert abort.await_args.kwargs["state"]["first_map_evidence"] == "first_final.png"
    assert game.gate_map_phase == "driving"


async def test_final_map_reanchors_an_outside_position_before_recheck(monkeypatch):
    x, y = parking.TARGET
    outside = (x, .934), 0.
    returned = (x, .928), 0.
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None),
                           gate_map_phase="driving")
    phases = []

    async def read_map(game):
        phases.append(game.gate_map_phase)
        return outside if len(phases) == 1 else returned

    positions = ((x, y), (x, .930), (x, .923), (x, .923))
    minis = ((object(), 0., (parking.SOUTH_GATE_LANDMARK, point)) for point in positions)
    monkeypatch.setattr(parking, "vehicle_map_fix", read_map)
    monkeypatch.setattr(parking, "_parked_minimap", AsyncMock(side_effect=minis))
    monkeypatch.setattr(parking, "_brake_to_rest", AsyncMock())

    point, heading, trace = await parking.align_parking(game, tracked_pose=(parking.TARGET, 0.))

    assert (point, heading) == returned
    assert phases == ["final", "final_verify"]
    assert len(trace) == 1
    assert trace[0]["start"] == outside[0]
    assert trace[0]["end"] == pytest.approx((x, y))
    assert trace[0]["position_source"] == "south_gate_landmark"


def test_rounded_tip_fit_resists_asymmetric_edge_pixel():
    mask = np.zeros((60, 60), np.uint8)
    head = np.int32([(29, 14), (31, 14), (41, 33), (30, 31), (19, 33)])
    tail = np.int32([(25, 35), (35, 35), (30, 41)])
    cv2.fillPoly(mask, [head, tail], 255)
    cv2.line(mask, (31, 14), (32, 12), 255, 1)

    assert abs(math.degrees(arrow_mask(mask))) > 4.
    assert abs(math.degrees(arrow_mask(mask, refine_north=True))) < 2.
