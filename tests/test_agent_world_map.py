"""Replay a map, a misplaced click, and the two separate cancel controls."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.list_tools import ScrollToText, search_list
from cloud_nte.game.agent.tools.registry import Hud, ToolContext
from cloud_nte.game.agent.world_map import map_hints, map_shift, map_surface
from cloud_nte.game.common import map_icons
from cloud_nte.game.common.visual import GameFrame, load_template
from tests.test_agent_session import fake_game, fake_provider, launch


def world_map(*, pin=False):
    image = np.zeros((1080, 1920, 3), np.uint8)
    for y in (364, 772):
        cv2.circle(image, (96, y), 16, (215,) * 3, -1)
        cv2.line(image, (87, y), (105, y), (34,) * 3, 3)
    cv2.line(image, (96, 355), (96, 373), (34,) * 3, 3)
    for radius, color in ((15, (135, 205, 248)), (11, (38,) * 3), (7, (135, 205, 248))):
        cv2.circle(image, (1152, 149), radius, color, -1)
    icon = load_template(Path(map_icons.__file__).parents[1] / "assets/map_phone.png")
    h, w = icon.shape[:2]
    for x, y in [(683, 677), (1003, 168)]:
        image[y : y + h, x : x + w] = icon
    if pin:
        image //= 2
        image[302:693, 410:1513] = 226
        for x in (530, 1050):
            image[715:775, x : x + 340] = 215
    return image


def frame(image, idx=1):
    return GameFrame(image, b"", image.shape[1], image.shape[0], time.monotonic(), video_frames=idx)


def scene(game, page):
    seq = 0
    game.vision = SimpleNamespace(text_line=Mock(return_value=("创建图钉 (15/100)", 0.98)))

    async def shot(*, fresh):
        nonlocal seq
        seq += 1
        game.current = frame(page(), seq)
        return game.current

    game.frame = shot


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (960, 540), (640, 360)])
def test_visible_marker_yields_opposite_drag_and_nearest_landmark_first(size):
    pixels = cv2.resize(world_map(), size, interpolation=cv2.INTER_AREA)
    hints = map_hints(pixels)
    assert hints["view"] == "大地图"
    assert hints["target"] == pytest.approx([0.6, 0.138], abs=0.002)
    gesture = hints["drag"]
    assert gesture["start_x"] > gesture["end_x"] and gesture["start_y"] < gesture["end_y"]
    if size[0] >= 960:
        assert hints["stations"][0][0] == "电话亭"
        assert hints["stations"][0][1:] == pytest.approx([0.534, 0.176], abs=0.002)
    assert map_surface(cv2.resize(world_map(pin=True), size)) == "pin"
    # A world scene containing an icon, or a second copy of the plus,
    # must not be taken for the map.
    image = world_map()
    image[750:790, 70:120] = image[342:382, 70:120]
    assert not map_hints(image)
    assert not map_hints(np.full_like(image, 216))


def test_pan_feedback_uses_landmarks_not_distance_requested_or_ambient_animation():
    tile = np.random.default_rng(7).integers(0, 135, (540, 960, 3), dtype=np.uint8)
    moved = cv2.warpAffine(tile, np.float32([[1, 0, -60], [0, 1, 115]]), (960, 540))
    assert map_shift(tile, moved) == pytest.approx((-0.0625, 0.213), abs=0.002)
    # Real map inertia can leave just a strip at the edge in common.
    far = cv2.warpAffine(tile, np.float32([[1, 0, -220], [0, 1, 444]]), (960, 540))
    assert map_shift(tile, far) == pytest.approx((-0.229, 0.822), abs=0.002)
    assert map_shift(tile, tile) == (0, 0)
    assert map_shift(tile, np.zeros_like(tile)) is None
    single = np.zeros_like(tile)
    single[194:222, 300:328] = tile[194:222, 300:328]
    assert map_shift(single, single) is None


@pytest.mark.parametrize("kind", ["anthropic", "openai", "gemini"])
def test_lists_remain_available_outside_map_for_each_provider(kind):
    reg = build_registry()

    def names(view):
        return {t.get("function", t)["name"] for t in reg.schemas(kind, None, map_view=view)}

    assert "scroll_to_text" in names("")
    assert not names("map") & {"scroll_to_text", "run_action_batch"}
    assert {"drag", "scroll", "click_point"} <= names("map")
    assert names("pin") == {"click_point", "finish_task", "ask_human", "wait_ms"}


async def test_replay_wrong_list_tool_skips_eight_wheels_and_follows_with_real_drag():
    game, ctl = fake_game()
    pixels = world_map()
    scene(game, lambda: pixels)
    game.scroll = AsyncMock()
    game.drag = AsyncMock()
    args = dict(start_x=0.5, start_y=0.38, end_x=0.46, end_y=0.525)
    provider = fake_provider(
        Decision("找传送", "scroll_to_text", dict(query="传送", direction="down")),
        Decision("平移", "drag", args),
        Decision("核对"),
    )
    task = await launch(
        game,
        ctl,
        provider,
        goal="自动推进当前剧情任务",
        steps=None,
        mode="auto_play",
        use_som=False,
    )
    assert "模型已回复" in await task
    payload = provider.decide.await_args_list[0].kwargs
    assert "scroll_to_text" not in [tool["function"]["name"] for tool in payload["tools"]]
    assert "scroll_to_text" not in payload["prompt"]
    assert "run_input_sequence" not in payload["prompt"]
    context = json.loads(payload["prompt"].splitlines()[-1])
    assert context["world_map"]["drag"] == args and "minimap" not in context
    assert "大地图" in provider.decide.await_args_list[1].kwargs["prompt"]
    game.scroll.assert_not_awaited()
    game.drag.assert_awaited_once_with((0.5, 0.38), (0.46, 0.525), settle=0.42)
    game.map_ready.assert_not_awaited()
    assert not any(
        m["kind"] in {"approval_request", "progress"} for m in ctl.agent_session.messages
    )


async def test_map_appearing_during_list_search_stops_before_wheel_or_ocr():
    game, ctl = fake_game()
    game.scroll = AsyncMock()
    ctx = ToolContext(
        game,
        ctl,
        Hud("menu", frame(np.zeros((540, 960, 3), np.uint8))),
        read_frame=AsyncMock(return_value=frame(world_map(), 2)),
    )
    result = await search_list(ctx, ScrollToText(query="传送"))
    assert not result.ok and result.data["gestures"] == 0 and "drag" in result.summary
    game.scroll.assert_not_awaited()
    game.texts.assert_not_awaited()


async def test_yolo_misclick_recovers_once_with_no_extra_model_request():
    game, ctl = fake_game()
    page = game.browser.page
    normal, pin = world_map(), world_map(pin=True)
    scene(game, lambda: pin if page.mouse.down.await_count == 1 else normal)
    provider = fake_provider(
        Decision("定位", "click_point", {"x": 0.69, "y": 0.2}),
        Decision("核对地图"),
    )
    task = await launch(
        game,
        ctl,
        provider,
        goal="按任务指引前往乐园",
        mode="auto_play",
        use_som=False,
        steps=None,
    )
    assert "模型已回复" in await task
    results = [m for m in ctl.agent_session.messages if m["kind"] == "tool_result"]
    assert len(results) == 2 and results[1]["tool_args"] == {"x": 0.365, "y": 0.69}
    assert results[1]["tool_result"]["data"]["verified"]
    assert provider.decide.await_count == 2 and page.mouse.up.await_count == 2
    assert "打开了图钉窗口" in provider.decide.await_args_list[-1].kwargs["prompt"]


@pytest.mark.parametrize("title,score", [("编辑图钉", 0.98), ("创建图钉", 0.39)])
async def test_existing_or_ambiguous_pin_is_never_modified(title, score):
    game, ctl = fake_game()
    pin = world_map(pin=True)
    scene(game, lambda: pin)
    game.vision.text_line.return_value = title, score
    game.browser.page.evaluate = AsyncMock(return_value="empty")
    provider = fake_provider(
        Decision("取消", "click_point", {"x": 0.365, "y": 0.69}),
        Decision("说明"),
    )
    job = await launch(game, ctl, provider, goal="退出新建图钉", mode="auto_play", use_som=False)
    assert "回复" in await job
    game.browser.page.mouse.down.assert_not_awaited()
    game.browser.page.locator.return_value.click.assert_not_called()
    assert any("未核实「创建图钉」" in m["text"] for m in ctl.agent_session.messages)


@pytest.mark.parametrize("x,y", [(0.357, 0.512), (0.634, 0.69)])
async def test_pin_never_clicks_remarks_or_submit(x, y):
    game, ctl = fake_game()
    pin = world_map(pin=True)
    scene(game, lambda: pin)
    provider = fake_provider(Decision("取消", "click_point", dict(x=x, y=y)), Decision("核对"))
    job = await launch(game, ctl, provider, goal="关闭弹窗", mode="auto_play", use_som=False)
    assert "回复" in await job
    game.browser.page.mouse.down.assert_not_awaited()
    assert not any(m["kind"] == "approval_request" for m in ctl.agent_session.messages)


@pytest.mark.parametrize("mode", ["auto_play", "suggest"])
async def test_observation_alone_never_dismisses_editor(mode):
    game, ctl = fake_game()
    pin = world_map(pin=True)
    scene(game, lambda: pin)
    game.browser.page.evaluate = AsyncMock(return_value="empty")
    provider = fake_provider(Decision("创建图钉"))
    job = await launch(game, ctl, provider, goal="只看画面，不操作", mode=mode, use_som=False)
    assert "回复" in await job
    game.browser.page.mouse.down.assert_not_awaited()
    game.browser.page.locator.return_value.count.assert_awaited()


async def test_nonempty_editor_stops_without_sending_stale_actions_or_requesting_model():
    game, ctl = fake_game()
    game.browser.page.evaluate = AsyncMock(return_value="filled")
    provider = fake_provider(Decision("关闭", "click_point", {"x": 0.365, "y": 0.69}))
    job = await launch(game, ctl, provider, goal="前往任务", mode="auto_play", use_som=False)
    assert "未提交" in await job
    provider.decide.assert_not_awaited()
    game.browser.page.mouse.down.assert_not_awaited()


@pytest.mark.parametrize("always_slow", [False, True])
async def test_cold_start_refreshes_one_stale_map_before_upload(always_slow):
    game, ctl = fake_game()
    pixels = world_map()
    reads = 0

    async def delayed(*, fresh):
        nonlocal reads
        reads += 1
        game.current = frame(pixels, reads)
        if always_slow or reads == 1:
            game.current.captured_at -= 7
        return game.current

    game.frame = delayed
    provider = fake_provider(Decision("只看大地图"))
    job = await launch(game, ctl, provider, goal="只观察", mode="auto_play", use_som=False)
    result = await job
    assert reads == 2
    if always_slow:
        assert "图像处理超时" in result
        provider.decide.assert_not_awaited()
    else:
        assert "回复" in result
        provider.decide.assert_awaited_once()
        payload = json.loads(provider.decide.await_args.kwargs["prompt"].splitlines()[-1])
        assert payload["frame_id"] == 2
    game.browser.page.mouse.down.assert_not_awaited()
