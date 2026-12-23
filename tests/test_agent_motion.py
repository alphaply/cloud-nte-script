"""Live control semantics exercised against a synthetic video feed."""

import asyncio
import math
from dataclasses import replace
from unittest.mock import call

import cv2
import numpy as np
import pytest

from cloud_nte.game.agent.calibration import CameraCalibration
from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.route import motion, steering, track
from cloud_nte.game.agent.tools.sequence import held_keys
from tests.test_agent_batch_and_skills import context
from tests.test_agent_session import fake_game, fake_provider, launch


@pytest.mark.parametrize("text", [
    "不要按住W", "按住找 W", "按住W 3 秒", "帮我按住W然后开菜单",
    "按住W？", "按住W到门口", "你能按住 W 吗", "按住 F", "按住WS",
])
def test_only_an_exact_hold_is_unbounded(text):
    assert not held_keys(text)
    assert held_keys("按住 W，直到我说停") == ("w",)
    assert held_keys("请一直按住 Shift + WD 键") == ("Shift", "w", "d")


@pytest.mark.parametrize("stop", ["停", "松开 W", "emergency", "agent_stop", "video"])
async def test_manual_hold_is_local_and_every_exit_releases_the_keyboard(stop):
    game, ctl = fake_game()
    provider = fake_provider()
    task = await launch(
        game, ctl, provider, goal="按住 W，直到我说停", mode="auto_play", steps=None, use_som=False
    )
    io = game.browser.input
    async with asyncio.timeout(2):
        while not io.key_down.await_count:
            await asyncio.sleep(0.001)
    assert ctl.agent_session.progress["phase"] == "holding"
    io.key_down.assert_awaited_once_with("w")
    io.release.assert_not_awaited()
    if stop == "video":
        game.color = 0
        assert "画面变黑" in await asyncio.wait_for(task, 2)
    else:
        event = {"type": stop} if stop in ("emergency", "agent_stop") else {
            "type": "agent_steer", "text": stop
        }
        await ctl.dispatch(event)
        assert task.cancelled()
    io.release.assert_awaited()
    provider.decide.assert_not_awaited()
    assert not ctl.agent_session.usage["calls"]


async def test_sequence_holds_w_through_wait_and_turn_and_releases_at_the_end():
    ctx = await context("visual")
    io = ctx.game.browser.input
    operations = [
        dict(action="key_down", key="w"),
        dict(action="sleep", ms=55),
        dict(action="turn_camera", dx=113, ms=160),
        dict(action="wait", ms=45),
        dict(action="key_up", key="w"),
    ]
    result = await build_registry().execute(
        "run_input_sequence", dict(events=operations), ctx, "auto_play"
    )
    assert result.ok and result.data["duration_ms"] >= 240
    assert io.mock_calls[0] == call.key_down("w")
    assert io.mock_calls[-2:] == [call.key_up("w"), call.release()]
    assert all(op[0] == "move_relative" for op in io.mock_calls[1:-2])
    assert sum(op.args[0] for op in io.move_relative.await_args_list) == 113
    ctx.ask.assert_not_awaited()


async def test_forward_jump_keeps_w_held_across_space_and_follow_up():
    ctx = await context("visual")
    registry = build_registry()
    registry.validate("move_direction", dict(direction="w", duration_ms=6000), "visual")
    result = await registry.execute(
        "move_direction",
        dict(direction="w", duration_ms=250, jump=True,
             follow=[dict(direction="wd", duration_ms=150)]),
        ctx, "auto_play",
    )
    assert ctx.game.browser.input.mock_calls == [
        call.key_down("w"), call.hold("Space", 0.06), call.key_down("d"), call.release(),
    ]
    assert result.ok and result.data["jumps"] == 1 and "空格" in result.summary
    ctx.ask.assert_not_awaited()


async def test_invalid_sequence_rejected_before_input_and_long_sleep_cancellable():
    ctx = await context("visual")
    registry = build_registry()
    io = ctx.game.browser.input
    events = [dict(action="key_down", key="w"), dict(action="sleep", ms=12000)]
    for bad in [
        dict(action="key_up", key="a"),
        dict(action="key_down", key="s"),
        dict(action="key_down", key="f"),
        dict(action="sleep", ms=300),
    ]:
        with pytest.raises(AgentError):
            await registry.execute("run_input_sequence", dict(events=[*events, bad]), ctx, "auto_play")
    assert not io.mock_calls
    task = asyncio.create_task(
        registry.execute("run_input_sequence", dict(events=events), ctx, "auto_play")
    )
    async with asyncio.timeout(2):
        while not io.key_down.await_count:
            await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    io.release.assert_awaited()


def route_frame(line=True):
    pixels = np.full((1080, 1920, 3), 25, np.uint8)
    gold = (115, 214, 251)
    cv2.fillConvexPoly(pixels, np.array([(170, 148), (160, 168), (180, 168)]), gold)
    cv2.circle(pixels, (170, 176), 4, gold, -1)
    if line:
        cv2.line(pixels, (154, 156), (75, 96), (231, 192, 38), 7)
    return pixels


def test_route_uses_a_unique_cyan_line_and_has_no_blind_turnaround():
    pixels = route_frame()
    current = track(pixels)
    assert current and math.radians(-60) < current.course < math.radians(-45)
    assert steering(current, CameraCalibration()) < 0
    assert steering(replace(current, heading=current.course), CameraCalibration()) == 0
    assert steering(replace(current, heading=current.course + math.pi), CameraCalibration()) is None
    assert not motion(current.tile, current.tile)
    assert motion(current.tile, np.zeros_like(current.tile))
    assert not track(route_frame(False))
    assert not track(np.zeros_like(pixels))
    cv2.line(pixels, (188, 156), (262, 96), (231, 192, 38), 7)
    assert not track(pixels)


def test_route_joins_near_side_of_bend_when_starting_off_road():
    pixels = route_frame(False)
    bend = np.array([(138, 218), (89, 141), (42, 169)])
    cv2.polylines(pixels, [bend], False, (231, 192, 38), 8)
    sample = track(pixels)
    assert sample and -135 < math.degrees(sample.course) < -105


def test_yellow_story_line_can_be_interrupted_by_a_map_icon():
    pixels = route_frame(False)
    for y in (187, 221):
        cv2.line(pixels, (170, y), (170, y + 14), (25, 219, 239), 8)
    sample = track(pixels)
    assert sample and sample.color == "黄线" and abs(math.degrees(sample.course)) > 175
    cv2.line(pixels, (185, 143), (255, 90), (231, 192, 38), 7)
    assert not track(pixels)


async def test_route_holds_forward_and_steers_until_the_line_ends():
    ctx = await context("visual")
    frame = replace(ctx.hud.frame, pixels=route_frame(), width=1920, height=1080)
    ctx.hud = replace(ctx.hud, frame=frame)
    frames = iter([frame, frame, replace(frame, pixels=route_frame(False))])

    async def read():
        return next(frames)

    ctx.read_frame = read
    result = await build_registry().execute("follow_route", {}, ctx, "auto_play")
    assert result.ok and "蓝线" in result.summary
    assert result.data["reads"] == 3 and result.data["turns"] == 2
    io = ctx.game.browser.input
    assert io.key_down.await_args_list == [call("Shift"), call("w")]
    assert all(v.args[0] < 0 for v in io.move_relative.await_args_list)
    assert io.mock_calls[-1] == call.release()
    ctx.ask.assert_not_awaited()


async def test_direct_waits_out_black_transition_without_sending_it_to_model():
    game, ctl = fake_game()
    original = game.frame
    calls = 0

    async def transition(**kwargs):
        nonlocal calls
        calls += 1
        game.color = 0 if calls in (3, 4) else 220
        return await original(**kwargs)

    game.frame = transition
    provider = fake_provider(Decision("", "press_key", {"key": "m"}), Decision("已恢复"))
    task = await launch(game, ctl, provider, mode="auto_play", steps=None, use_som=False)
    assert "回复" in await asyncio.wait_for(task, 3)
    assert provider.decide.await_count == 2 and calls >= 5
    for request in provider.decide.await_args_list:
        frame = cv2.imdecode(np.frombuffer(request.kwargs["jpeg"], np.uint8), cv2.IMREAD_COLOR)
        assert frame[50, 50].mean() > 200
