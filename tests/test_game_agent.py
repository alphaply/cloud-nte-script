"""No real provider, account, controller profile or network required."""

import asyncio
import base64
import json
import sqlite3
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import httpx
import numpy as np
import pytest

from cloud_nte.game.agent import runtime
from cloud_nte.game.agent.model import (
    SCENES,
    Advance,
    AgentError,
    Provider,
    Request,
    Stop,
    Talk,
    Turn,
    Walk,
    decide,
    parse_call,
)
from cloud_nte.game.agent.perception import (
    DIALOGUE_BODY,
    DIALOGUE_OPTIONS,
    INTERACTION,
    Observation,
    Observer,
    model_image,
    recognize,
)
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.inspection.control import InspectionControl
from cloud_nte.runtime.browser import TaskError

PROVIDER = Provider("https://api.deepseek.com", "deepseek-flash", "mock-secret")
EXECUTE = Request(goal="靠近目标", execute=True, steps=2)


def payload(tool, args):
    function = {"name": tool, "arguments": json.dumps(args)}
    message = {"tool_calls": [{"type": "function", "function": function}]}
    return {"choices": [{"finish_reason": "tool_calls", "message": message}]}


@pytest.mark.parametrize(
    "tool,args",
    [
        ("walk", {"key": "f", "ms": 500}),
        ("walk", {"key": "w", "ms": 2501}),
        ("walk", {"key": "w", "ms": "500"}),
        ("walk", {"key": "w", "ms": 500, "then": "claim"}),
        ("turn", {"dx": 0, "dy": 0}),
        ("turn", {"dx": 351, "dy": 0}),
        ("turn", {"dx": True, "dy": 1}),
        ("talk", {}),
        ("advance", {"lines": 1}),
        ("action", {"name": "gifts"}),
        ("click", {"x": 0.5, "y": 0.6}),
        ("stop", {"reason": "private data"}),
    ],
)
def test_only_bounded_scene_specific_tools(tool, args):
    with pytest.raises(AgentError):
        parse_call(payload(tool, args), SCENES["world"])


def test_reject_ambiguous_or_incomplete_output():
    for reason in ("length", "tool_calls"):
        data = payload("wait", {"ms": 300})
        data["choices"][0]["finish_reason"] = reason
        if reason == "tool_calls":
            data["choices"][0]["message"]["tool_calls"] *= 2
        with pytest.raises(AgentError):
            parse_call(data, SCENES["world"])


def test_explicit_config_and_no_key_in_diagnostics(monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_AGENT_API_KEY", "mock-secret")
    monkeypatch.delenv("CLOUD_NTE_AGENT_BASE_URL", raising=False)
    monkeypatch.delenv("CLOUD_NTE_AGENT_MODEL", raising=False)
    assert Provider.load("env") == PROVIDER
    assert "mock-secret" not in str(PROVIDER.public()) + repr(PROVIDER)
    for url in [
        "http://example.net",
        "https://name:pass@example.net",
        "https://example.net?token=private",
        "https://example.net/#private",
    ]:
        with pytest.raises(AgentError):
            Provider(url, "anything", "key")
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE app_preferences(key, value)")
        with pytest.raises(AgentError):
            Provider.load("settings", db)
        db.execute(
            "INSERT INTO app_preferences VALUES ('vision_llm', ?)",
            (
                json.dumps(
                    {
                        "enabled": True,
                        "base_url": "http://127.0.0.1:9999/v1",
                        "model": "local",
                    }
                ),
            ),
        )
        local = Provider.load("settings", db)
        assert local.api_key == "" and local.public()["host"] == "127.0.0.1:9999"


@pytest.mark.parametrize("provider", [PROVIDER, Provider("http://localhost:8080/v1", "local", "")])
async def test_chat_completions_contract_masking_and_history_limit(provider):
    pixels = np.full((1080, 1920, 3), 250, np.uint8)
    jpeg = model_image(pixels)

    async def receive(request):
        assert str(request.url) == provider.base_url + "/chat/completions"
        body = json.loads(request.content)
        assert "mock-secret" not in str(body)
        if provider.deepseek:
            assert request.headers["authorization"] == "Bearer mock-secret"
            assert body["thinking"] == {"type": "disabled"}
        else:
            assert "authorization" not in request.headers and "thinking" not in body
        prompt, image = body["messages"][1]["content"]
        assert json.loads(prompt["text"])["最近记录"] == [1, 2, 3, 4, 5]
        assert [tool["function"]["name"] for tool in body["tools"]] == list(SCENES["world"])
        data = base64.b64decode(image["image_url"]["url"].split(",")[1])
        decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        assert decoded.shape == (720, 1280, 3) and decoded[1, 1].mean() > 240
        assert decoded[-20:].max() < 8 and decoded[-80, :200].max() < 8
        return httpx.Response(200, json=payload("walk", {"key": "w", "ms": 600}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        action = await decide(client, provider, "目标", "world", jpeg, list(range(6)))
    assert action == Walk(key="w", ms=600)
    assert pixels.min() == 250


@pytest.mark.parametrize("code", [200, 307, 401, 429, 503])
async def test_http_failures_do_not_retry_or_leak_response(code):
    handler = Mock(
        return_value=httpx.Response(
            code, headers={"Location": "https://other.invalid"}, text="mock-secret"
        )
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AgentError) as exc:
            await decide(client, PROVIDER, "目标", "world", b"jpeg", [])
    handler.assert_called_once()
    assert "mock-secret" not in str(exc.value)


def observed(scene="world", value=0, line="", seq=1):
    pixels = np.full((360, 640, 3), value, np.uint8)
    frame = GameFrame(pixels, b"", 640, 360, time.monotonic(), video_frames=seq)
    return Observation(scene, frame, line)


def fake_game():
    io = SimpleNamespace(hold=AsyncMock(), move_relative=AsyncMock(), release=AsyncMock())
    page = Mock()
    page.locator.return_value.count = AsyncMock(return_value=0)
    source = SimpleNamespace(
        fast_game_capture=False, last_capture_source="video_canvas", last_game_video_frames=1
    )
    return SimpleNamespace(
        browser=SimpleNamespace(input=io, page=page, frames=source),
        tap=AsyncMock(),
        vision=SimpleNamespace(text=Mock(return_value={"texts": [], "boxes": []})),
        texts=AsyncMock(return_value=[]),
        markers=AsyncMock(return_value=[]),
        frame=AsyncMock(),
        map_ready=AsyncMock(return_value=True),
    )


def hit(name):
    return TextHit(name, 0.98, 0.5, 0.5, 0.1, 0.1)


async def test_scene_requires_positive_evidence_and_stops_at_choices():
    game = fake_game()
    frame = observed().frame
    labels = {INTERACTION: [hit("F")]}
    game.texts.side_effect = lambda roi: labels.get(roi, [])
    assert (await recognize(game, frame)).scene == "world"
    labels[INTERACTION].append(hit("交谈"))
    assert (await recognize(game, frame)).scene == "talk"
    game.markers.return_value = [hit("skip")]
    labels[DIALOGUE_BODY] = [hit("你好")]
    with pytest.raises(AgentError, match="普通对白"):
        await recognize(game, frame)
    labels[(0.42, 0.70, 0.16, 0.10)] = [hit("向导")]
    assert (await recognize(game, frame)).scene == "dialogue"
    labels[DIALOGUE_OPTIONS] = [hit("选第一项")]
    with pytest.raises(AgentError, match="选项"):
        await recognize(game, frame)
    labels.clear()
    labels[NOTICE_REGION] = [hit("账号已在其他设备登录，此客户端被强制下线")]
    with pytest.raises(TaskError, match="其他设备"):
        await recognize(game, frame)
    game.browser.input.release.assert_awaited_once()


async def test_never_send_page_or_frozen_frame(monkeypatch):
    game = fake_game()
    model = AsyncMock()
    monkeypatch.setattr(runtime, "decide", model)
    game.frame.return_value = observed().frame
    game.browser.frames.last_capture_source = "screenshot"
    assert "禁止上传" in await runtime.run_agent(game, PROVIDER, EXECUTE, Mock())
    assert not game.browser.frames.fast_game_capture
    game.browser.frames.last_capture_source = "video_canvas"
    observer = Observer(game)
    await observer.read()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.08):
            await observer.read()
    model.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("scenario", ["preview", "switched", "changed", "line", "stop"])
async def test_suggestions_and_stale_calls_have_no_effect(monkeypatch, scenario):
    game, first = fake_game(), observed()
    second = first
    action = Walk(key="w", ms=400)
    if scenario == "switched":
        second = observed("talk")
    if scenario == "changed":
        second = observed(value=180)
    if scenario == "line":
        first, second = observed("dialogue", line="第一句"), observed("dialogue", line="第二句")
        action = Advance(lines=2)
    if scenario == "stop":
        action = Stop(reason="risk")
    monkeypatch.setattr(Observer, "observe", AsyncMock(side_effect=[first, second]))
    monkeypatch.setattr(runtime, "decide", AsyncMock(return_value=action))
    request = Request(goal="看看") if scenario == "preview" else EXECUTE
    result = await runtime.run_agent(game, PROVIDER, request, Mock())
    if scenario == "preview":
        assert "仅建议" in result
        game.browser.input.release.assert_not_awaited()
    elif scenario == "stop":
        assert "敏感" in result
    else:
        assert "已丢弃" in result
    game.tap.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("action", [Walk(key="a", ms=500), Turn(dx=40, dy=-10), Talk()])
async def test_uses_local_input_and_checks_again_after_last_step(monkeypatch, action):
    game = fake_game()
    before = observed("talk" if isinstance(action, Talk) else "world")
    current = observed(before.scene)
    before.frame.captured_at -= 12  # Slow decisions can execute after a successful fresh check.
    after = observed("dialogue" if isinstance(action, Talk) else "world", value=100)
    monkeypatch.setattr(Observer, "observe", AsyncMock(side_effect=[before, current, after]))
    monkeypatch.setattr(runtime, "decide", AsyncMock(return_value=action))
    log = Mock()
    reason = await runtime.run_agent(
        game, PROVIDER, Request(goal="试一次", execute=True, steps=1), log
    )
    assert "步数上限" in reason and "新帧" in log.call_args.args[0]
    if isinstance(action, Talk):
        game.browser.input.hold.assert_awaited_once_with("f", 0.12)
    if isinstance(action, Walk):
        game.browser.input.hold.assert_awaited_once_with("a", 0.5)
    if isinstance(action, Turn):
        game.browser.input.move_relative.assert_awaited_once_with(40, -10)
    game.browser.input.release.assert_awaited_once()


async def test_one_request_for_multiple_lines_without_replaying_a_stuck_click(monkeypatch):
    game = fake_game()
    first = observed("dialogue", line="第一句")
    second = replace(first, line="第二句")
    monkeypatch.setattr(Observer, "observe", AsyncMock(side_effect=[first, first, second, second]))
    model = AsyncMock(return_value=Advance(lines=4))
    monkeypatch.setattr(runtime, "decide", model)
    assert "对白未变化" in await runtime.run_agent(game, PROVIDER, EXECUTE, Mock())
    model.assert_awaited_once()
    assert game.tap.await_count == 2


async def test_takeover_cancels_pending_model_and_does_not_resume(monkeypatch):
    game = fake_game()
    control = InspectionControl(game.browser)
    control.ready = True
    event = {"type": "agent_start", "request": EXECUTE.model_dump()}
    with pytest.raises(ValueError, match="--agent"):
        await control.dispatch(event)
    control.agent_provider = PROVIDER
    with pytest.raises(ValueError):
        await control.dispatch({"type": "agent_start", "request": {"goal": " ", "steps": 1000}})
    await control.dispatch(event)
    status = await control.dispatch({"type": "status"})
    assert status["agent"]["running"] and "mock-secret" not in str(status)
    with pytest.raises(ValueError):
        await control.dispatch({"type": "schedule", "steps": [{"name": "map"}]})
    game.browser.page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"width": 640}
    )
    started = asyncio.Event()

    async def pending(*args):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(Observer, "observe", AsyncMock(return_value=observed()))
    monkeypatch.setattr(runtime, "decide", pending)
    task = control.start_step(runtime.run_agent(game, PROVIDER, EXECUTE, Mock()), "Agent")
    await asyncio.wait_for(started.wait(), 2)
    owner = await control.dispatch({"type": "take"})
    assert task.cancelled() and not control.running and control.agent_request is None
    control.complete(task)
    await control.dispatch({"type": "return", "id": owner})
    assert control.returned and not control.running
    game.browser.input.hold.assert_not_awaited()
    game.browser.input.release.assert_awaited()


async def test_stop_during_walk_releases_before_returning(monkeypatch):
    game = fake_game()
    control = InspectionControl(game.browser)
    control.ready = True
    control.agent_provider = PROVIDER
    await control.dispatch({"type": "agent_start", "request": EXECUTE.model_dump()})
    started = asyncio.Event()

    async def hold(*args):
        started.set()
        await asyncio.sleep(30)

    game.browser.input.hold = hold
    monkeypatch.setattr(Observer, "observe", AsyncMock(return_value=observed()))
    monkeypatch.setattr(runtime, "decide", AsyncMock(return_value=Walk(key="w", ms=2000)))
    task = control.start_step(runtime.run_agent(game, PROVIDER, EXECUTE, Mock()), "Agent")
    await asyncio.wait_for(started.wait(), 2)
    await control.dispatch({"type": "agent_stop"})
    assert task.cancelled() and not control.running
    game.browser.input.release.assert_awaited_once()


async def test_reobserve_and_include_verified_scene_in_next_request(monkeypatch):
    game, before, after = fake_game(), observed(), observed("talk", value=50, seq=4)
    monkeypatch.setattr(Observer, "observe", AsyncMock(side_effect=[before, before, after]))
    decide_once = AsyncMock(side_effect=[Walk(key="w", ms=600), Stop(reason="done")])
    monkeypatch.setattr(runtime, "decide", decide_once)
    assert "请核对" in await runtime.run_agent(game, PROVIDER, EXECUTE, Mock())
    assert decide_once.await_count == 2
    assert decide_once.await_args.args[3] == "talk"
    assert "对话提示" in decide_once.await_args.args[-1][-1]
    game.browser.input.hold.assert_awaited_once_with("w", 0.6)


async def test_timeout_never_retries_or_executes(monkeypatch):
    game = fake_game()
    monkeypatch.setattr(Observer, "observe", AsyncMock(return_value=observed()))
    model = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(runtime, "decide", model)
    assert "等待模型超时" in await runtime.run_agent(game, PROVIDER, EXECUTE, Mock())
    model.assert_awaited_once()
    game.browser.input.hold.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()


async def test_cloud_notice_stops_before_upload(monkeypatch):
    game = fake_game()
    game.frame.return_value = observed().frame
    game.browser.page.locator.return_value.count.return_value = 1
    model = AsyncMock()
    monkeypatch.setattr(runtime, "decide", model)
    with pytest.raises(TaskError, match="云服务提示"):
        await runtime.run_agent(game, PROVIDER, EXECUTE, Mock())
    model.assert_not_awaited()
    game.browser.input.hold.assert_not_awaited()
