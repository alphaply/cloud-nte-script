import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist_laser
from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
from scripts.audit_heist_routes import RouteTrace

FIXTURES = Path(__file__).parent / "fixtures"


def scene(name):
    return cv2.imread(str(FIXTURES / "heist_lg1" / f"{name}.jpg"))


@pytest.mark.parametrize("state", ["clear", "lit"])
def test_recognize_only_the_intended_gate_in_cloud_frames(state):
    assert heist_laser.stair_state(scene(f"stairs_{state}")) == state
    for index in (1, 2):
        frame = scene(f"corridor{index}_{state}")
        assert heist_laser.corridor_state(frame, f"corridor_{index}") == state
        assert heist_laser.corridor_state(frame, f"corridor_{3 - index}") == "unknown"
    assert heist_laser.corridor_state(scene(f"corridor1_aligned_{state}"), "corridor_1") == state


def test_blank_wall_and_red_carpet_never_confirm_passage():
    red = cv2.imread(str(FIXTURES / "heist_red_carpet.png"))
    assert heist_laser.stair_state(np.zeros((300, 330, 3), np.uint8)) == "unknown"
    for gate in ("corridor_1", "corridor_2"):
        assert heist_laser.corridor_state(cv2.resize(red, (960, 344)), gate) == "unknown"


def test_far_gate_cannot_hold_the_near_gate_closed():
    assert heist_laser.corridor_state(scene("corridor1_retracting"), "corridor_1") == "lit"
    assert heist_laser.corridor_state(scene("corridor1_far_lit"), "corridor_1") == "clear"


def test_glint_from_the_patrol_on_inactive_stair_sockets():
    assert heist_laser.stair_state(scene("stairs_glint")) == "clear"


def test_second_gate_beyond_the_lamps_uses_the_far_hall():
    lit = scene("corridor2_past_lamps_lit")
    assert heist_laser.corridor_lamps(lit, "corridor_2") is None
    assert heist_laser.corridor_state(lit, "corridor_2") == "lit"
    assert heist_laser.corridor_state(scene("corridor2_past_lamps_clear"), "corridor_2") == "clear"
    clear = scene("corridor2_clear")
    clear[:, :275] = clear[:, 690:] = 0
    assert heist_laser.corridor_lamps(clear, "corridor_2") is None
    assert heist_laser.corridor_state(clear, "corridor_2") == "clear"


@pytest.mark.parametrize("state", ["clear", "lit"])
def test_near_second_gate_is_recognized_when_the_two_sockets_are_offset(state):
    pixels = scene(f"corridor2_near_offset_{state}")
    assert heist_laser.corridor_lamps(pixels, "corridor_2") is None
    assert heist_laser.corridor_state(pixels, "corridor_2") == state
    assert heist_laser.corridor_state(pixels, "corridor_1") == "unknown"


def test_first_gate_distinguishes_a_bright_core_from_a_residual_line():
    for name, energized in (("corridor1_bright_core", True), ("corridor1_residual_line", False)):
        pixels = scene(name)
        pose = heist_laser.corridor_lamps(pixels, "corridor_1")
        assert pose is not None and heist_laser.corridor_state(pixels, "corridor_1") == "lit"
        assert heist_laser.first_gate_core_lit(pixels, pose) is energized


def test_read_the_patrol_footprint_on_the_floor():
    assert heist_laser.patrol_depth(scene("patrol_far")) < heist_laser.patrol_depth(scene("patrol_near"))
    assert heist_laser.patrol_depth(np.zeros((170, 360, 3), np.uint8)) is None
    for state in ("near", "open"):
        assert heist_laser.patrol_state(scene(f"door_{state}"), "door") == state


async def test_gallery_waits_for_the_visible_beam_to_leave_the_exit_aisle(monkeypatch):
    lit = cv2.imread(str(FIXTURES / "heist_gallery_exit_scan.png"))
    dim = cv2.imread(str(FIXTURES / "heist_gallery_exit_clear.png"))
    for pixels, state in ((lit, "near"), (dim, "open"), (np.zeros_like(lit), "unknown")):
        assert heist_laser.patrol_state(pixels, "gallery_exit") == state
    route = route_replay(monkeypatch, [dim, lit, dim])
    await heist_laser.wait_for_patrol(route, "gallery_exit", time_out=1)
    route.checkpoint.assert_called_with("patrol_passed:gallery_exit")


@pytest.mark.parametrize("exit_available", [True, False])
async def test_gallery_keeps_moving_when_exit_one_has_been_confirmed(exit_available):
    from cloud_nte.game.heist_stages import BrowserHeistPathB

    adapter = RouteTrace(0, 1, asynchronous=True)
    route = BrowserHeistPathB(adapter)
    route.exit_state[1] = exit_available
    adapter.wait_for_gallery_scanner = AsyncMock()
    adapter.send_key_down = AsyncMock(side_effect=TaskError("first_motion", "离开出口"))
    with pytest.raises(TaskError, match="离开出口"):
        await route.lg2_wp1_remains()
    adapter.send_key_down.assert_awaited_once_with("w")
    assert adapter.wait_for_gallery_scanner.await_count == int(not exit_available)


def route_replay(monkeypatch, samples, *, source="video_tiles", age=0):
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(heist_laser, "time", SimpleNamespace(monotonic=lambda: clock.now))
    pending = iter(samples)

    async def capture():
        pixels = next(pending, samples[-1])
        if pixels is not None:
            return SimpleNamespace(pixels=pixels, captured_at=clock.now - age, source=source)

    async def sleep(seconds):
        clock.now += seconds

    return SimpleNamespace(
        held=set(), mouse_held=set(), pick=False, observation_lock=asyncio.Lock(),
        frames=SimpleNamespace(layout={"hud": ()}, size=(1, 1), capture=capture),
        check=Mock(), checkpoint=Mock(), on_checkpoint=None, pixels="old", sleep=sleep,
        send_key=AsyncMock(), send_key_down=AsyncMock(), send_key_up=AsyncMock(),
        game=SimpleNamespace(ctx=SimpleNamespace(log=Mock())),
    )


@pytest.mark.parametrize("samples,passes", [
    (["lit", "lit", "clear", "clear", "clear"], True),
    (["clear"], False),
    (["lit"], False),
    ([None], False),
    (["lit", "unknown", "clear"], False),
    (["lit", "transition", "clear", "clear", "clear"], True),
    (["lit"] + ["transition"] * 16 + ["clear"], False),
    (["lit", "clear"] + [None] * 12 + ["clear"], False),
])
async def test_corridor_requires_a_fresh_edge_and_two_clear_frames(monkeypatch, samples, passes):
    monkeypatch.setattr(heist_laser, "corridor_state", lambda pixels, gate: pixels)
    monkeypatch.setattr(heist_laser, "corridor_lamps", lambda *_: None)
    route = route_replay(monkeypatch, samples)
    if passes:
        await heist_laser.wait_for_laser_window(route, "corridor_2", time_out=.8)
        route.checkpoint.assert_called_with("laser_clear:corridor_2")
    else:
        with pytest.raises(TaskError, match="走廊第二道") as error:
            await heist_laser.wait_for_laser_window(route, "corridor_2", time_out=.8)
        assert error.value.details["gate"] == "corridor_2"
        route.send_key_down.assert_not_awaited()
    assert route.frames.layout == {"hud": ()} and route.frames.size == (1, 1)
    assert route.pixels is None


def test_gallery_laser_identifies_powered_emitters_in_live_frames():
    assert heist_laser.gallery_lit_gate(scene("gallery_gate_lit")) == ((668, 116), (668, 239))
    assert heist_laser.gallery_lit_gate(scene("gallery_gate_clear")) is None
    assert heist_laser.gallery_lit_gate(scene("gallery_gate_near")) == ((534, 77), (534, 232))


def test_gallery_laser_identifies_rays_when_the_left_column_hides_the_emitters():
    gate = heist_laser.gallery_occluded_laser(scene("gallery_gate_hidden"))
    assert gate is not None and all(375 <= x <= 390 for x, _ in gate)
    assert heist_laser.gallery_occluded_laser(scene("gallery_gate_reflections")) is None


@pytest.mark.parametrize("samples,locked", [
    (["lit"], True),
    (["lit", "clear", "clear"], False),
    (["lit", "shifted"], False),
    (["lit"] + [None] * 8 + ["lit", "clear"], False),
])
async def test_gallery_gate_locks_only_with_continuous_light_at_the_same_gate(monkeypatch, samples, locked):
    poses = {"lit": ((668, 116), (668, 239)), "shifted": ((702, 116), (702, 239))}
    monkeypatch.setattr(heist_laser, "gallery_lit_gate", poses.get)
    monkeypatch.setattr(heist_laser, "LASER_LOCK_SECONDS", .18)
    route = route_replay(monkeypatch, samples)
    if locked:
        with pytest.raises(TaskError) as error:
            await heist_laser.wait_for_gallery_laser(route, "gallery", time_out=1)
        assert error.value.code == "heist_laser_locked"
    else:
        await heist_laser.wait_for_gallery_laser(route, "gallery", time_out=1)
    route.send_key.assert_not_awaited()


async def test_continuously_powered_corridor_gate_is_a_retryable_alarm(monkeypatch):
    monkeypatch.setattr(heist_laser, "corridor_state", lambda pixels, gate: pixels)
    monkeypatch.setattr(heist_laser, "LASER_LOCK_SECONDS", .18)
    route = route_replay(monkeypatch, ["lit"])
    with pytest.raises(TaskError) as error:
        await heist_laser.wait_for_laser_window(route, "corridor_2", time_out=1)
    assert error.value.code == "heist_laser_locked"
    route.send_key.assert_not_awaited()


@pytest.mark.parametrize("spans,move,passes", [([176], None, True), ([192, 177], "s", True),
                                               ([224, 181], "s", True),
                                               ([150, 181], "w", True), ([150, 151], "w", False),
                                               ([305], None, False)])
async def test_first_gate_waits_at_a_verified_distance(monkeypatch, spans, move, passes):
    monkeypatch.setattr(heist_laser, "corridor_lamps", lambda span, gate: (490, span))
    route = route_replay(monkeypatch, spans)
    if passes:
        assert await heist_laser.align_corridor_entrance(route) == spans[-1]
    else:
        with pytest.raises(TaskError, match="起步位置"):
            await heist_laser.align_corridor_entrance(route)
    assert route.send_key.await_count == int(move is not None)
    if move:
        assert route.send_key.await_args.args == (move,)
        assert 0 < route.send_key.await_args.kwargs["down_time"] <= 1.35


@pytest.mark.parametrize("cycle,passes", [
    (["clear"] * 20 + ["lit"] * 29 + ["clear"] * 26 + ["lit"] * 16, True),
    (["clear"] * 12 + ["lit"] * 45 + ["clear"] * 12 + ["lit"] * 30, True),
    (["clear"] * 12 + ["lit"] * 30 + ["glow"] * 21 + ["clear"] * 6 + ["lit"] * 30, True),
    (["clear"] * 10 + ["lit"] * 32 + ["clear"] * 6 + ["glow"] * 19 + ["lit"] * 30, True),
    (["clear"] * 10 + ["lit"] * 16 + [None] * 11 + ["lit"] * 3
     + ["clear"] * 19 + [None] * 10 + ["lit"] * 35, True),
    (["lit"] * 14 + ["clear"] * 20 + ["lit"] * 15, True),
    (["clear"] * 10 + ["lit"] * 32 + ["glow"] * 25 + ["lit"] * 30, False),
    (["clear"] * 12 + ["lit"] * 51 + ["clear"] * 5 + ["lit"] * 35, False),
    (["clear"] * 20 + ["lit"] * 10 + ["clear"] * 26 + ["lit"] * 16, False),
    (["lit"], False),
    (["clear"] * 20 + ["lit"] * 29 + ["clear"] * 22 + ["unknown", "lit"], False),
])
async def test_first_gate_times_a_continuous_run_from_a_measured_pulse(monkeypatch, cycle, passes):
    route = route_replay(monkeypatch, cycle)
    monkeypatch.setattr(heist_laser, "align_corridor_entrance", AsyncMock(return_value=180))
    monkeypatch.setattr(heist_laser, "corridor_lamps", lambda pixels, gate: (495, 180))
    monkeypatch.setattr(heist_laser, "corridor_state", lambda pixels, gate: "lit" if pixels == "glow" else pixels)
    monkeypatch.setattr(heist_laser, "first_gate_core_lit", lambda pixels, pose: pixels == "lit")
    if passes:
        runup = await heist_laser.wait_for_laser_window(route, "corridor_1", time_out=4)
        assert .65 < runup < .85
        route.checkpoint.assert_called_with("laser_runup:corridor_1")
    else:
        with pytest.raises(TaskError, match="完整亮灭周期"):
            await heist_laser.wait_for_laser_window(route, "corridor_1", time_out=4)
        route.send_key.assert_not_awaited()


async def test_first_gate_skips_a_missed_launch_and_uses_the_next_cycle(monkeypatch):
    pulse = ["lit"] * 33 + ["clear"] * 24
    route = route_replay(monkeypatch, ["clear"] * 8 + pulse * 4)
    monkeypatch.setattr(heist_laser, "align_corridor_entrance", AsyncMock(return_value=167))
    monkeypatch.setattr(heist_laser, "corridor_lamps", lambda *_: (495, 167))
    monkeypatch.setattr(heist_laser, "corridor_state", lambda pixels, _: pixels)
    monkeypatch.setattr(heist_laser, "first_gate_core_lit", lambda *_: True)
    sleep = route.sleep
    delayed = False

    async def delay_first_launch(seconds):
        nonlocal delayed
        if seconds > .1 and not delayed:
            delayed = True
            seconds += .2
        await sleep(seconds)

    route.sleep = delay_first_launch
    await heist_laser.wait_for_laser_window(route, "corridor_1", time_out=8)
    assert delayed
    events = [call.args[0] for call in route.checkpoint.call_args_list]
    assert sum(name.startswith("laser_cycle:corridor_1:") for name in events) == 2
    assert events.count("laser_runup:corridor_1") == 1


async def test_second_gate_check_reports_that_the_first_gate_was_not_crossed(monkeypatch):
    pixels = scene("corridor1_short_after_run")
    assert heist_laser.corridor_state(pixels, "corridor_1") == "clear"
    assert heist_laser.corridor_state(pixels, "corridor_2") == "unknown"
    route = route_replay(monkeypatch, [pixels])
    with pytest.raises(TaskError) as caught:
        await heist_laser.wait_for_laser_window(route, "corridor_2", time_out=.5)
    assert caught.value.code == "heist_corridor_1_short"


@pytest.mark.parametrize("source,age,code", [
    ("video_tiles", .6, "heist_laser_window_unconfirmed"),
    ("screenshot", 0, "heist_frame_stale"),
])
async def test_stale_or_fallback_frames_stop_with_pickup_released(monkeypatch, source, age, code):
    route = route_replay(monkeypatch, ["clear"], source=source, age=age)
    route.pick = True
    with pytest.raises(TaskError) as error:
        await heist_laser.wait_for_laser_window(route, "stairs", time_out=.5)
    assert error.value.code == code
    route.send_key_up.assert_awaited_once_with("f")
    route.send_key_down.assert_not_awaited()
    assert route.frames.layout == {"hud": ()}


async def test_stairs_skip_a_stale_video_frame_and_use_subsequent_live_frames(monkeypatch):
    route = route_replay(monkeypatch, [scene("stairs_lit"), scene("stairs_clear")])
    capture = route.frames.capture
    calls = 0

    async def with_delay():
        nonlocal calls
        frame = await capture()
        calls += 1
        if calls == 1:
            frame.captured_at -= .6
        return frame

    route.frames.capture = with_delay
    await heist_laser.wait_for_laser_window(route, "stairs", time_out=1)
    route.checkpoint.assert_called_with("laser_clear:stairs")
    assert calls >= 3


async def test_stairs_resume_pickup_only_after_identifying_open_emitters(monkeypatch):
    route = route_replay(monkeypatch, [scene("stairs_lit"), scene("stairs_clear")])
    route.pick = True
    await heist_laser.wait_for_laser_window(route, "stairs")
    route.send_key_up.assert_awaited_once_with("f")
    route.send_key_down.assert_awaited_once_with("f")
    route.checkpoint.assert_called_with("laser_clear:stairs")


async def test_dark_stair_emitters_with_a_scan_on_the_runner_do_not_release_movement(monkeypatch):
    floor = scene("stair_scan_on_runner")
    left, center, right, bottom = heist_laser.stair_scan_footprint(floor)
    assert left < 235 < right and 195 < bottom < 213
    height, width = heist_laser.STAIR_REGION[-1], heist_laser.STAIR_REGION[-2]
    atlas = np.zeros((height + floor.shape[0], width, 3), np.uint8)
    atlas[:height] = scene("stairs_clear")[:height, :width]
    atlas[height:, :floor.shape[1]] = floor
    route = route_replay(monkeypatch, [atlas])
    with pytest.raises(TaskError) as error:
        await heist_laser.wait_for_laser_window(route, "stairs")
    assert error.value.code == "heist_stair_scan_overlap"
    route.send_key_down.assert_not_awaited()

    assert center < 244 and heist_laser.patrol_state(scene("stair_lane_near"), "stair_lane") == "near"
    assert heist_laser.patrol_state(floor, "stair_lane") == "open"
    assert heist_laser.patrol_state(np.zeros_like(floor), "stair_lane") == "unknown"


async def test_patrol_moving_toward_the_runner_does_not_release_the_crossing(monkeypatch):
    monkeypatch.setattr(heist_laser, "patrol_state", lambda state, position: state)
    for samples, passes in [(["open"], False), (["approaching", "near"], False),
                            (["approaching", "near", "open"], True)]:
        route = route_replay(monkeypatch, samples)
        if passes:
            await heist_laser.wait_for_patrol(route, "carpet", time_out=.8)
            route.checkpoint.assert_called_with("patrol_passed:carpet")
        else:
            with pytest.raises(TaskError) as error:
                await heist_laser.wait_for_patrol(route, "carpet", time_out=.8)
            assert error.value.code == "heist_patrol_unconfirmed"


async def test_visible_clear_carpet_can_release_without_waiting_for_a_close_pass(monkeypatch):
    pixels = scene("patrol_open")
    assert heist_laser.patrol_state(pixels, "carpet") == "open"
    route = route_replay(monkeypatch, [pixels])
    await heist_laser.wait_for_patrol(route, "carpet", time_out=1.5)
    route.checkpoint.assert_called_with("patrol_passed:carpet")


async def test_fixed_corridor_keeps_upstream_timing_between_the_two_w_holds():
    adapter = RouteTrace(0, 1, asynchronous=True)
    adapter.wait_for_laser_window = AsyncMock(side_effect=AssertionError("gate polling interrupts the run"))
    await HeistPathB(adapter).lg1_wp2()
    start = adapter.events.index(["send_key_up", ["f"], {}])
    assert adapter.events[start+1:start+10] == [
        ["sleep", [2.93], {}], ["send_key_down", ["w"], {}], ["sleep", [2.01], {}],
        ["send_key_up", ["w"], {}], ["sleep", [.44], {}], ["start_interaction_watch", [], {}],
        ["send_key_down", ["w"], {}], ["sleep", [8.51], {}], ["send_key_up", ["w"], {}],
    ]

