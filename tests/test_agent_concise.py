"""Exercise the real rolling window with synthetic video and offline model transports."""

import asyncio
import base64
import json
import time
from dataclasses import replace
from unittest.mock import AsyncMock, call

import cv2
import httpx
import numpy as np
import pytest

from cloud_nte.game.agent import runtime
from cloud_nte.game.agent.model import AgentError, ChatRequest
from cloud_nte.game.agent.providers import AgentProfile, Decision, make_provider
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.registry import ToolResult
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import GameFrame
from cloud_nte.runtime.browser import TaskError
from tests.test_agent_session import fake_game, fake_provider, hit
from tests.test_agent_tools import context

NAMES = {
    "click_point",
    "drag",
    "scroll",
    "turn_camera",
    "press_key",
    "move_direction",
    "run_input_sequence",
    "type_text",
    "wait_ms",
    "finish_task",
    "ask_human",
}


def test_default_toolset_and_strict_settings():
    request = ChatRequest(goal="前进")
    assert request.concise and request.visual_window == 4 and not request.allow_combat
    assert not ChatRequest(goal="核对编号", use_som=True).concise
    for bad in [0, 7, "3", False, 2.5]:
        with pytest.raises(ValueError):
            ChatRequest(goal="前进", visual_window=bad)
    with pytest.raises(ValueError):
        ChatRequest(goal="前进", tool_mode="concise", use_som=True)
    registry = build_registry()
    for kind in ("openai", "gemini", "anthropic"):
        for combat in (False, True):
            tools = registry.schemas(kind, None, concise=True, combat=combat)
            assert {t.get("function", t)["name"] for t in tools} == (
                NAMES | ({"run_auto_combat"} if combat else set())
            )
            assert '"title"' not in json.dumps(tools)
            assert len(json.dumps(tools)) < len(json.dumps(registry.schemas(kind, None)))
    assert len(registry.schemas("openai", None)) == 22


@pytest.mark.parametrize("name", ["open_weekly_list", "follow_route", "run_auto_combat"])
async def test_no_local_skill_or_unadvertised_call_in_concise_mode(name):
    game, ctl = fake_game()
    provider = fake_provider(Decision(tool_name=name))
    await ctl.dispatch(dict(type="agent_chat", text="打开周本", mode="auto_play"))
    reason = await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    assert "未开放" in reason and provider.decide.await_count == 1
    assert game.browser.input.mock_calls == [call.release()]


async def test_chord_sequence_click_and_smooth_drag():
    ctx = context("visual")
    registry = build_registry()
    io = ctx.game.browser.input
    await registry.execute("press_key", dict(key="w", modifier="Shift"), ctx, "auto_play")
    assert io.mock_calls == [call.key_down("Shift"), call.hold("w", 0.08), call.release()]
    io.reset_mock()
    events = [
        dict(action="key_down", key="Shift"),
        dict(action="key_down", key="w"),
        dict(action="turn_camera", dx=-16, ms=100),
        dict(action="wait", ms=20),
        dict(action="press_key", key="Space"),
        dict(action="key_up", key="w"),
        dict(action="key_up", key="Shift"),
        dict(action="press_key", key="e", ms=20),
    ]
    await registry.execute("run_input_sequence", dict(events=events), ctx, "auto_play")
    assert io.key_down.await_args_list == [call("Shift"), call("w")]
    assert io.hold.await_args_list == [call("Space", 0.08), call("e", 0.02)]
    assert sum(c.args[0] for c in io.move_relative.await_args_list) == -16
    assert io.mock_calls[-1] == call.release()
    mouse = ctx.game.browser.page.mouse
    await registry.execute(
        "click_point", dict(x=0.3, y=0.4, count=2, button="middle"), ctx, "auto_play"
    )
    assert (
        mouse.up.await_args_list
        == mouse.down.await_args_list
        == [
            call(button="middle"),
            call(button="middle", click_count=2),
        ]
    )
    ctx.read_frame = AsyncMock(return_value=ctx.hud.frame)
    drag = dict(start_x=0.4, start_y=0.8, end_x=0.6, end_y=0.1, steps=24)
    await registry.execute("drag", drag, ctx, "auto_play")
    assert mouse.move.await_args.kwargs["steps"] == 24
    mouse.up.assert_awaited()
    for name, args in [
        ("drag", dict(drag, steps=49)),
        ("click_point", dict(x=0.3, y=0.4, count=3)),
        ("press_key", dict(key="Tab", modifier="Shift")),
        ("run_input_sequence", dict(events=[*events, dict(action="wait", ms=12000)])),
    ]:
        with pytest.raises(AgentError):
            await registry.execute(name, args, ctx, "auto_play")


def reply(kind, index, done):
    name, args = "wait_ms", {"ms": 200}
    key = f"step_{index}"
    if kind == "anthropic":
        block = (
            dict(type="text", text="完成")
            if done
            else dict(type="tool_use", id=key, name=name, input=args)
        )
        return dict(content=[block], stop_reason="end_turn" if done else "tool_use")
    if kind == "gemini":
        part = (
            dict(text="完成")
            if done
            else dict(functionCall=dict(name=name, args=args), thoughtSignature=f"signature{index}")
        )
        return dict(candidates=[dict(finishReason="STOP", content=dict(parts=[part]))])
    message = dict(content="完成")
    if not done:
        fn = dict(name=name, arguments=json.dumps(args))
        message = dict(tool_calls=[dict(id=key, type="function", function=fn)])
    return dict(choices=[dict(finish_reason="stop" if done else "tool_calls", message=message)])


def frames(kind, body, step):
    if kind == "openai":
        assert body["parallel_tool_calls"] is False
        system, first, *rest = body["messages"]
        assert system["role"] == "system" and first["role"] == "user"
        for number in range(1, step):
            assistant, tool = rest[:2]
            rest = rest[2:]
            assert assistant["role"] == "assistant" and tool["role"] == "tool"
            (invoke,) = assistant["tool_calls"]
            assert invoke["id"] == tool["tool_call_id"] == f"step_{number}"
            assert json.loads(invoke["function"]["arguments"]) == {"ms": 200}
            assert isinstance(tool["content"], str) and "Δ=" in tool["content"]
            if rest and rest[0]["role"] == "user":
                label, picture = rest.pop(0)["content"]
                assert f"第 {number} 步 wait_ms" in label["text"] and "+" in label["text"]
                assert picture["type"] == "image_url"
        assert not rest
        return [
            block["image_url"]["url"].split(",")[1]
            for row in body["messages"]
            if row["role"] == "user"
            for block in row["content"]
            if block["type"] == "image_url"
        ]
    if kind == "anthropic":
        assert body["system"]
        first, *rest = body["messages"]
        blocks = list(first["content"])
        assert len(rest) == 2 * (step - 1)
        for number, (assistant, user) in enumerate(zip(rest[::2], rest[1::2]), 1):
            use, result = assistant["content"][0], user["content"][0]
            assert use["type"] == "tool_use" and result["type"] == "tool_result"
            assert use["id"] == result["tool_use_id"] == f"step_{number}"
            assert "Δ=" in result["content"][0]["text"]
            blocks.extend(result["content"])
        return [b["source"]["data"] for b in blocks if b["type"] == "image"]
    assert body["systemInstruction"]
    first, *rest = body["contents"]
    assert len(rest) == 2 * (step - 1)
    for number, (model, user) in enumerate(zip(rest[::2], rest[1::2]), 1):
        assert model["role"] == "model" and user["role"] == "user"
        assert model["parts"][0]["thoughtSignature"] == f"signature{number}"
        invoke = model["parts"][0]["functionCall"]
        response = user["parts"][0]["functionResponse"]
        assert invoke["name"] == response["name"] == "wait_ms"
        assert "Δ=" in response["response"]["result"]
        if len(user["parts"]) > 1:
            assert "inlineData" in user["parts"][1]
    return [
        p["inlineData"]["data"]
        for row in body["contents"]
        for p in row["parts"]
        if "inlineData" in p
    ]


def decode(data):
    return cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_COLOR)


@pytest.mark.parametrize(
    "kind,size", [("openai", 4), ("openai", 1), ("anthropic", 2), ("gemini", 3)]
)
async def test_visual_window_mock_transport(kind, size, monkeypatch):
    game, ctl = fake_game()
    session = ctl.agent_session
    session.planner.before = AsyncMock(side_effect=AssertionError("no planner"))
    monkeypatch.setattr(runtime, "scan_hud", AsyncMock(side_effect=AssertionError("no HUD")))
    requests = []
    counter = 0

    async def frame(*, fresh):
        nonlocal counter
        counter += 1
        pixels = np.full((900, 1600, 3), 30 * counter, np.uint8)
        pixels[855:] = pixels[711:, :368] = 255
        game.current = GameFrame(pixels, b"", 1600, 900, time.monotonic(), video_frames=counter)
        return game.current

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=reply(kind, len(requests), len(requests) == 6))

    game.frame = frame
    profile = AgentProfile("https://test.invalid/v1", "group/deepseek", "offline-only", kind=kind)
    provider = make_provider(profile, transport=httpx.MockTransport(respond))
    await ctl.dispatch(
        dict(
            type="agent_chat",
            text="打开周本",
            mode="auto_play",
            visual_window=size,
            compact_vision=size == 3,
        )
    )
    reason = await session.run(game, ctl.agent_request, provider=provider)
    assert reason == "模型已回复" and len(requests) == 6 and counter == 6
    assert all(c.args == (NOTICE_REGION,) for c in game.texts.await_args_list)
    session.planner.before.assert_not_awaited()
    assert session.usage["pictures"] == sum(min(n, size) for n in range(1, 7))
    assert len(session.thumbnails) == 5
    assert "/9j/" not in str(session.messages) and "signature" not in str(session.messages)
    for step, body in enumerate(requests, 1):
        images = frames(kind, body, step)
        assert len(images) == min(step, size)
        for offset, data in enumerate(reversed(images)):
            image = decode(data)
            assert image.shape[1] == (640 if offset else 1280 if size == 3 else 1600)
            assert abs(float(image[50, 50].mean()) - 30 * (step - offset)) < 3
            assert image[-8:].max() < 8 and image[-45, 20].max() < 8
    assert all(decode(data).shape == (360, 640, 3) for data in session.thumbnails.values())
    session.clear()
    assert not session.thumbnails


async def test_suggestion_with_no_history_and_no_input():
    game, ctl = fake_game()
    provider = fake_provider(Decision("", "press_key", {"key": "w"}))
    await ctl.dispatch(dict(type="agent_chat", text="该怎么走"))
    assert "仅建议" in await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    context = provider.decide.await_args.kwargs["context"]
    assert context.system and not context.turns and not game.browser.input.mock_calls
    assert not ctl.agent_session.thumbnails


@pytest.mark.parametrize("boundary", ["editor", "account", "stale", "emergency"])
async def test_concise_guards(boundary):
    game, ctl = fake_game()
    started = asyncio.Event()
    game.browser.input.key_down.side_effect = lambda *_: started.set()
    if boundary == "editor":
        game.browser.page.evaluate = AsyncMock(side_effect=["", "filled"])
    if boundary == "account":
        game.texts.return_value = [hit("账号已在其他设备登录，此客户端被强制下线")]
    if boundary == "stale":
        original = game.frame

        async def stale(**kwargs):
            shot = await original(**kwargs)
            shot.stale = True
            return shot

        game.frame = stale
    provider = fake_provider(Decision("", "move_direction", dict(direction="w", duration_ms=6000)))
    await ctl.dispatch(dict(type="agent_chat", text="前进", mode="auto_play"))
    task = ctl.start_step(
        ctl.agent_session.run(game, ctl.agent_request, provider=provider), "Agent"
    )
    if boundary == "emergency":
        await asyncio.wait_for(started.wait(), 2)
        await ctl.dispatch(dict(type="emergency"))
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled() and ctl.paused_agent.concise
    elif boundary == "account":
        with pytest.raises(TaskError):
            await task
    else:
        assert ("输入框" if boundary == "editor" else "视频帧") in await task
    if boundary != "emergency":
        game.browser.input.key_down.assert_not_awaited()
    game.browser.input.release.assert_awaited()


async def test_long_round_bounds_text_and_previews_and_resume_drops_visual_context():
    game, ctl = fake_game()
    session = ctl.agent_session
    spec = session.registry.specs["wait_ms"]

    async def no_delay(*args):
        return ToolResult(True, "本地等待")

    session.registry.specs["wait_ms"] = replace(spec, handler=no_delay)
    provider = fake_provider(
        *(Decision("", "wait_ms", {"ms": 200}, call_id="duplicate") for _ in range(24)),
        Decision("结束"),
    )
    await ctl.dispatch(dict(type="agent_chat", text="观察变化", mode="auto_play", visual_window=6))
    assert await session.run(game, ctl.agent_request, provider=provider) == "模型已回复"
    last = provider.decide.await_args.kwargs
    turns = last["context"].turns
    assert len(turns) == len({t.call_id for t in turns}) == 6
    assert not last["context"].initial and last["context"].history_size == 5
    earlier = json.loads(last["prompt"])["earlier"]
    assert len(earlier) == 12 and "wait_ms →" in earlier[-1]
    assert len(session.thumbnails) == 12 and "/9j/" not in str(session.ledger.summary())
    assert "疑似未变化" in turns[-1].receipt
    req = session.pause(ctl.agent_request)
    session.begin(req, resume=True, note="换了方向")
    provider = fake_provider(Decision("继续"))
    await session.run(game, req, provider=provider)
    assert not provider.decide.await_args.kwargs["context"].turns
    assert "换了方向" in provider.decide.await_args.kwargs["prompt"]


async def test_classic_direct_can_use_window_and_legacy_single_picture():
    for size in (1, 4):
        game, ctl = fake_game()
        provider = fake_provider(Decision("", "wait_ms", {"ms": 200}), Decision("完成"))
        await ctl.dispatch(
            dict(
                type="agent_chat",
                text="看前方",
                mode="auto_play",
                tool_mode="classic",
                visual_window=size,
            )
        )
        assert (
            await ctl.agent_session.run(game, ctl.agent_request, provider=provider) == "模型已回复"
        )
        sent = provider.decide.await_args.kwargs
        assert len(sent["tools"]) == 22
        if size == 1:
            assert "context" not in sent
        else:
            assert sent["context"].history_size == 1
