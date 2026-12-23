"""Synthetic minimap and key sequences. No game account, screenshots or LLM calls."""

import asyncio
import json
import math
from dataclasses import replace
from unittest.mock import AsyncMock, call

import cv2
import numpy as np
import pytest

from cloud_nte.game.agent.calibration import CameraCalibration
from cloud_nte.game.agent.minimap import (
    camera_heading,
    player_heading,
    relative,
    task_marker,
    tile_for,
)
from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.perception import WatchdogTrip
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.route import navigation_brief, steering, track
from tests.test_agent_batch_and_skills import context
from tests.test_agent_session import fake_game, fake_provider, launch

GOLD = (141, 211, 248)


def objective(pixels, point, *, above=False):
    cv2.circle(pixels, point, 13, (97, 158, 195), 3)
    cv2.circle(pixels, point, 10, (20, 24, 38), -1)
    cv2.circle(pixels, point, 6, GOLD, -1)
    if above:
        x, y = point
        cv2.fillConvexPoly(pixels, np.array([[x-5, y-19], [x, y-26], [x+5, y-19]]), (250,)*3)


def hud(point=(177, 187), *, camera=-16, above=False, line=False):
    pixels = np.full((1080, 1920, 3), 42, np.uint8)
    if camera is not None:
        cv2.ellipse(pixels, (170, 160), (46, 46), camera - 90, -45, 45, (75, 75, 75), -1)
    if point is not None:
        objective(pixels, point, above=above)
    if line:
        cv2.line(pixels, (170, 185), (170, 248), (25, 219, 239), 8)
    cv2.fillConvexPoly(pixels, np.array([(171, 141), (161, 163), (179, 163)]), GOLD)
    cv2.circle(pixels, (170, 170), 3, GOLD, -1)
    return pixels


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (960, 540)])
def test_distinguish_triangle_camera_cone_and_objective_at_each_size(size):
    frame = cv2.resize(hud(), size, interpolation=cv2.INTER_AREA)
    tile = tile_for(frame)
    mark = task_marker(tile)
    assert mark is not None and not mark.rim and not mark.above
    assert 158 < math.degrees(mark.bearing) < 168
    assert abs(relative(camera_heading(tile), math.radians(-16))) < 6
    info = navigation_brief(frame)
    assert "角色三角 12点" in info and "任务圆点 5点半" in info
    assert "圆点在镜头正后方" in info
    assert not track(frame)


@pytest.mark.parametrize("degrees,point", [(15, (119, 92)), (-71, (93, 115)), (-43, (115, 96))])
@pytest.mark.parametrize("side", [240, 160, 120])
def test_nearby_circle_cannot_reverse_the_player_arrow(degrees, point, side):
    tile = np.full((240, 240, 3), 42, np.uint8)
    objective(tile, point)
    rotation = cv2.getRotationMatrix2D((120, 116), -degrees, 1)
    shape = np.array([[[120, 97]], [[110, 119]], [[130, 119]], [[120, 126]]], np.float32)
    vertices = np.rint(cv2.transform(shape, rotation)).astype(np.int32).reshape(-1, 2)
    cv2.fillConvexPoly(tile, vertices[:3], GOLD)
    cv2.circle(tile, tuple(vertices[3]), 3, GOLD, -1)
    small = cv2.resize(tile, (side, side), interpolation=cv2.INTER_AREA)
    jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 88])[1]
    frame = cv2.resize(cv2.imdecode(jpeg, cv2.IMREAD_COLOR), (240, 240))
    orientation = player_heading(frame)
    assert orientation is not None and abs(relative(orientation, math.radians(degrees))) < 15


def test_marker_requires_one_ring_and_avatar_not_glow_or_an_icon():
    pixels = hud(None, camera=None)
    cv2.circle(pixels, (224, 179), 6, GOLD, -1)
    cv2.circle(pixels, (126, 179), 31, GOLD, 2)
    assert not task_marker(tile_for(pixels))
    assert "镜头" not in navigation_brief(pixels)
    objective(pixels, (233, 173))
    objective(pixels, (112, 105))
    assert not task_marker(tile_for(pixels))
    assert "任务圆点" not in navigation_brief(pixels)
    pixels[132:177, 150:190] = 42
    assert not navigation_brief(pixels)
    assert not navigation_brief(np.zeros((32, 32, 3), np.uint8))


def test_trend_no_invented_distance_or_floor_when_occluded():
    a, b = hud(), hud((177, 194))
    assert "圆点比上步更远" in navigation_brief(b, a)
    assert "圆点比上步更近" in navigation_brief(a, b)
    for dot, label in [(hud((216, 68)), "贴边"), (hud((205, 189), above=True), "楼层")]:
        assert label in navigation_brief(dot, a)
        assert "比上步" not in navigation_brief(dot, a)
        assert not track(dot, "marker")
    covered = hud((170, 167), camera=None)
    assert not track(covered, "marker")


def test_line_can_lead_away_from_goal_and_steering_uses_camera():
    frame = hud((216, 68), camera=180, line=True)
    info = navigation_brief(frame)
    assert "黄线 6点" in info and "黄线在镜头前方" in info
    assert "任务圆点 1点" in info
    sample = track(frame)
    assert abs(relative(sample.course, sample.heading)) > 160
    assert steering(sample, CameraCalibration()) == 0


async def test_current_cue_reaches_direct_prompt_once_and_does_not_leak_into_next_frame():
    game, ctl = fake_game()
    original = game.frame
    source = iter([hud(), hud(), np.full_like(hud(), 90)])

    async def read(**kwargs):
        frame = await original(**kwargs)
        game.current = replace(frame, pixels=next(source), width=1920, height=1080)
        return game.current

    game.frame = read
    provider = fake_provider(Decision("转向", "turn_camera", dict(dx=50, dy=0)), Decision("已观察"))
    task = await launch(
        game, ctl, provider, goal="你看小地图，找电梯", mode="auto_play", steps=None, use_som=False
    )
    assert "回复" in await task
    first, second = provider.decide.await_args_list
    assert "圆点在镜头正后方" in json.loads(first.kwargs["prompt"].splitlines()[-1])["minimap"]
    assert "别用鼠标点三维墙面" in first.kwargs["prompt"] and "室内走位首选" not in first.kwargs["prompt"]
    assert '"minimap":' not in second.kwargs["prompt"] and "5点半" not in second.kwargs["prompt"]
    assert ctl.agent_session.progress.get("minimap") == ""
    assert all(not f.kwargs.get("extra_images") for f in (first, second))
    assert ctl.agent_session.usage["pictures"] == 2
    game.map_ready.assert_not_awaited()


async def route_context(*pixels):
    ctx = await context("visual")
    frames = [replace(ctx.hud.frame, pixels=f, width=1920, height=1080) for f in pixels]
    ctx.hud = replace(ctx.hud, frame=frames[0])
    ctx.read_frame = AsyncMock(side_effect=frames[1:])
    return ctx


async def test_marker_follow_continuous_hold_release_sprint_and_stop_when_further_away():
    ctx = await route_context(*(hud((170 + x, 164), camera=90) for x in [68, 51, 32, 26, 32]))
    result = await build_registry().execute("follow_route", dict(guide="marker"), ctx, "auto_play")
    assert result.ok and result.data["reads"] == 4
    assert "正在远离" in result.data["stopped_reason"]
    assert ctx.game.browser.input.mock_calls == [
        call.key_down("Shift"), call.key_down("w"), call.key_up("Shift"), call.release(),
    ]
    ctx.ask.assert_not_awaited()


async def test_marker_loss_does_not_keep_running_or_fall_back_to_a_line():
    ctx = await route_context(hud((250, 164), camera=90), hud(None, camera=180, line=True))
    result = await build_registry().execute("follow_route", dict(guide="marker"), ctx, "auto_play")
    assert "不清晰" in result.data["status"]
    assert "stopped_reason" not in result.data
    assert ctx.game.browser.input.mock_calls[-1] == call.release()


async def test_turn_to_route_behind_then_walk_after_fresh_alignment_only():
    back = hud(None, camera=0, line=True)
    forward = hud(None, camera=180, line=True)
    for fresh in (back, forward):
        ctx = await route_context(back, fresh, hud(None))
        receipt = await build_registry().execute("follow_route", {}, ctx, "auto_play")
        io = ctx.game.browser.input
        assert receipt.ok and io.move_relative.await_count > 1
        assert (call.key_down("w") in io.mock_calls) == (fresh is forward)
        assert io.mock_calls[-1] == call.release()


async def test_steering_cancels_local_turn_before_any_blind_forward_input():
    ctx = await route_context(hud(None, camera=0, line=True))
    io = ctx.game.browser.input
    io.move_relative.side_effect = lambda *_: ctx.control.steer_queue.put_nowait("先别走")
    with pytest.raises(WatchdogTrip, match="纠偏"):
        await build_registry().execute("follow_route", {}, ctx, "auto_play")
    io.key_down.assert_not_awaited()
    io.release.assert_awaited()


async def test_turn_by_degrees_preserves_w_over_multiple_segments(tmp_path):
    ctx = await context("visual", data_dir=tmp_path)
    CameraCalibration(10, 5).save(tmp_path)
    args = dict(direction="wa", duration_ms=240, turn_deg=-25,
                follow=[dict(direction="w", duration_ms=180, turn_deg=10)])
    registry = build_registry()
    with pytest.raises(AgentError):
        registry.validate("move_direction", dict(**args, camera_dx=12), "visual")
    result = await asyncio.wait_for(registry.execute("move_direction", args, ctx, "auto_play"), 2)
    io = ctx.game.browser.input
    assert result.ok and result.data["camera_dx"] == -150
    assert io.key_down.await_args_list == [call("w"), call("a")]
    assert io.key_up.await_args_list == [call("a")]
    assert io.move_relative.await_count >= 4
    assert io.mock_calls[-1] == call.release()
