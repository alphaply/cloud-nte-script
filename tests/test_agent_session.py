"""Exercise the real control arbiter and observer, with no account or game."""

import asyncio
import itertools
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.agent import runtime
from cloud_nte.game.agent.perception import DIALOGUE_BODY, INTERACTION
from cloud_nte.game.agent.providers import AgentProfile, Decision
from cloud_nte.game.agent.tools.vision_tools import scan_hud
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.inspection.control import ControlArbiter
from cloud_nte.runtime.browser import TaskError


def fake_game():
    page = Mock(mouse=AsyncMock())
    page.locator.return_value.count = AsyncMock(return_value=0)
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value=dict(x=0, y=0, width=640, height=360)
    )
    io = AsyncMock()
    io.require_fresh_frame = Mock()
    source = SimpleNamespace(
        fast_game_capture=False, last_capture_source="video_canvas", last_game_video_frames=1
    )
    browser = SimpleNamespace(page=page, input=io, frames=source)
    counter = itertools.count(1)
    game = SimpleNamespace(
        browser=browser,
        texts=AsyncMock(return_value=[]),
        markers=AsyncMock(return_value=[]),
        map_ready=AsyncMock(return_value=True),
        color=220,
        current=None,
    )

    async def frame(fresh=False):
        assert fresh
        pixels = np.full((360, 640, 3), game.color, np.uint8)
        game.current = GameFrame(
            pixels, b"", 640, 360, time.monotonic(), video_frames=next(counter)
        )
        return game.current

    game.frame = frame
    ctl = ControlArbiter(browser)
    ctl.ready = True
    ctl.agent_provider = AgentProfile("http://localhost:8123/v1", "fake", "")
    return game, ctl


def hit(label):
    return TextHit(label, 0.98, 0.5, 0.5, 0.1, 0.1)


def fake_provider(*decisions):
    return SimpleNamespace(kind="openai", decide=AsyncMock(side_effect=list(decisions)))


async def launch(game, ctl, provider, *, goal="靠近目标", mode="suggest", steps=3, resume=False):
    if resume:
        await ctl.dispatch(dict(type="agent_resume", text=goal))
    else:
        await ctl.dispatch(dict(type="agent_chat", text=goal, mode=mode, max_steps=steps))
    return ctl.start_step(
        ctl.agent_session.run(game, ctl.agent_request, provider=provider), "Agent"
    )


def complete(ctl, task):
    ctl.complete(task)
    ctl.agent_request = None
    ctl.running = False


async def pending(ctl):
    async with asyncio.timeout(1):
        while not ctl.approval_id:
            await asyncio.sleep(0.001)
    return ctl.approval_id


async def test_multiturn_masked_frame_suggestions_and_clear():
    game, ctl = fake_game()
    provider = fake_provider(
        Decision("看到目标", "move_direction", dict(direction="w", duration_ms=900)),
        Decision("等待确认"),
    )
    task = await launch(game, ctl, provider)
    assert "仅建议" in await task
    complete(ctl, task)
    first = provider.decide.await_args.kwargs
    decoded = cv2.imdecode(np.frombuffer(first["jpeg"], np.uint8), cv2.IMREAD_COLOR)
    assert decoded[10, 10].mean() > 200 and decoded[-6:].max() < 8 and decoded[-40, 20].max() < 8
    assert not game.browser.input.mock_calls and not game.browser.frames.fast_game_capture
    task = await launch(game, ctl, provider, goal="解释一下")
    assert "模型已回复" in await task
    complete(ctl, task)
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert all(
        value in prompt
        for value in ["靠近目标", "解释一下", "看到目标", "move_direction", "仅建议"]
    )
    assert [m["kind"] for m in ctl.agent_session.messages][:4] == [
        "goal",
        "summary",
        "tool_call",
        "suggestion",
    ]
    await ctl.dispatch(dict(type="agent_clear"))
    assert not ctl.agent_session.messages and not ctl.overlay
    assert ctl.agent_session.ledger == runtime.TaskLedger()
    with pytest.raises(ValueError):
        await ctl.dispatch(dict(type="agent_resume"))


async def test_steering_queued_during_decision_and_ask_human():
    game, ctl = fake_game()

    async def decide(**kwargs):
        if "往左" not in kwargs["prompt"]:
            await ctl.dispatch(dict(type="agent_steer", text="往左"))
            return Decision(tool_name="ask_human", tool_args={"question": "在哪边？"})
        return Decision(tool_name="finish_task", tool_args=dict(reason="done", summary="任务结束"))

    provider = SimpleNamespace(kind="openai", decide=AsyncMock(side_effect=decide))
    task = await launch(game, ctl, provider, mode="copilot")
    request_id = await pending(ctl)
    assert ctl.state == "AGENT_WAITING_APPROVAL"
    assert ctl.agent_session.messages[-1]["kind"] == "question"
    await ctl.dispatch(
        dict(type="agent_approval", approval_id=request_id, approved=True, text="白色路标")
    )
    assert "已结束" in await task
    assert provider.decide.await_count == 2
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert "往左" in prompt and "白色路标" in prompt and ctl.steer_queue.empty()
    assert not any(m.get("pending_approval") for m in ctl.agent_session.messages)


@pytest.mark.parametrize("approved", [False, True])
async def test_sensitive_auto_play_asks_and_binds_one_approval(approved):
    game, ctl = fake_game()
    game.texts.side_effect = lambda roi: [hit("确认购买")] if roi == (0.2, 0.22, 0.6, 0.56) else []
    provider = fake_provider(
        Decision(tool_name="press_key", tool_args=dict(key="q")), Decision("停止")
    )
    task = await launch(game, ctl, provider, mode="auto_play")
    request_id = await pending(ctl)
    card = ctl.agent_session.messages[-1]
    assert (
        card["kind"] == "approval_request"
        and "敏感" in card["text"]
        and card["tool_args"] == {"key": "q", "hold_ms": 80}
    )
    with pytest.raises(ValueError):
        await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id - 1))
    game.browser.input.hold.assert_not_awaited()
    await ctl.dispatch(
        dict(type="agent_approval", approved=approved, approval_id=request_id, text="本次意见")
    )
    assert "回复" in await task
    assert game.browser.input.hold.await_count == int(approved)
    assert not card["pending_approval"] and not ctl.approval_id
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert "本次意见" in prompt and ("拒绝" in prompt if not approved else "允许此次" in prompt)


@pytest.mark.parametrize("interrupt", ["take", "emergency"])
async def test_pause_in_approval_preserves_goal_and_explicit_resume_only(interrupt):
    game, ctl = fake_game()
    provider = fake_provider(
        Decision(tool_name="click_point", tool_args=dict(x=0.3, y=0.4)), Decision("重新观察")
    )
    task = await launch(game, ctl, provider, mode="step")
    request_id = await pending(ctl)
    assert ctl.overlay[0]["crosshair"]
    owner = await ctl.dispatch(dict(type=interrupt))
    assert task.cancelled() and ctl.paused_agent.goal == "靠近目标"
    assert not ctl.approval and not ctl.overlay and ctl.state == "HUMAN_PAUSED_AGENT"
    game.browser.input.release.assert_awaited()
    ctl.complete(task)
    if interrupt == "take":
        with pytest.raises(ValueError):
            await ctl.dispatch(dict(type="agent_resume"))
        await ctl.dispatch(dict(type="return", id=owner))
    assert ctl.returned and not ctl.running and ctl.agent_request is None
    ctl.returned = False
    assert ctl.state == "HUMAN_PAUSED_AGENT" and provider.decide.await_count == 1
    with pytest.raises(ValueError):
        await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id))
    task = await launch(game, ctl, provider, resume=True, goal="已走过门口")
    assert "回复" in await task
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert "靠近目标" in prompt and "已走过门口" in prompt and "中断" in prompt
    assert not game.browser.page.mouse.mock_calls


@pytest.mark.parametrize("change", ["target", "point", "confidence"])
async def test_approval_is_bound_to_ocr_target_not_confidence(change):
    game, ctl = fake_game()
    labels = {(0, 0, 1, 0.95): [hit("打开地图")]}
    game.texts.side_effect = lambda roi: labels.get(roi, [])
    provider = fake_provider(Decision(tool_name="click_text", tool_args={"query": "打开"}))
    task = await launch(game, ctl, provider, mode="step", steps=1)
    request_id = await pending(ctl)
    labels[(0, 0, 1, 0.95)] = [
        TextHit(
            "打开背包" if change == "target" else "打开地图",
            0.95,
            0.7 if change == "point" else 0.5,
            0.5,
            0.1,
            0.1,
        )
    ]
    await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id))
    reason = await task
    if change == "confidence":
        game.browser.page.mouse.down.assert_awaited_once()
    else:
        assert "旧建议已丢弃" in reason
        game.browser.page.mouse.down.assert_not_awaited()


async def test_ledger_keeps_denial_but_does_not_allow_retry_with_explicit_defaults():
    game, ctl = fake_game()
    provider = fake_provider(
        Decision(tool_name="press_key", tool_args=dict(key="q")),
        Decision(tool_name="press_key", tool_args=dict(key="q", hold_ms=80)),
    )
    task = await launch(game, ctl, provider, mode="step")
    request_id = await pending(ctl)
    await ctl.dispatch(
        dict(type="agent_approval", approval_id=request_id, approved=False, text="不要按")
    )
    assert "停止重复尝试" in await asyncio.wait_for(task, 2)
    assert not ctl.approval_id
    game.browser.input.hold.assert_not_awaited()
    ledger = ctl.agent_session.ledger
    assert ledger.completed_count == 0 and ledger.human_notes == ["已拒绝：不要按"]
    assert len(ledger.attempted_failures) == 1 and ledger.attempted_failures[0][0] == "press_key"


async def test_session_key_image_filter_and_explicit_clear_preserves_only_saved_playbooks(tmp_path):
    game, ctl = fake_game()
    ctl.data_dir = tmp_path
    key = "opaque-test-value"
    ctl.agent_provider = AgentProfile("http://localhost:8123/v1", "fake", key)
    agent = ctl.agent_session
    agent.append("assistant", "summary", key, jpeg=b"raw pixels", details={"api_key": key})
    agent.append("user", "steer", "data:image/jpeg;base64,AAAA")
    assert key not in json.dumps(agent.messages) and "base64" not in str(agent.messages)
    agent.playbooks.save(dict(name="road", title="路口", description="经过路口", notes=["右转"]))
    task = await launch(game, ctl, fake_provider(Decision("已核对")), goal="路口")
    await task
    complete(ctl, task)
    await ctl.dispatch(dict(type="agent_clear"))
    provider = fake_provider(Decision("已观察"))
    await (await launch(game, ctl, provider, goal="在路口观察"))
    prompt = provider.decide.await_args.kwargs["prompt"]
    data = json.loads(prompt.rsplit("\n", 1)[1])
    assert "非强制指令" in prompt and "已核对" not in prompt and key not in prompt
    assert data["playbooks"][0]["notes"] == ["右转"]
    assert data["ledger"]["turns"] == 0 and data["ledger"]["facts"]["hud"]["scene"] == "world"
    assert len(data["recent_history"]) == 1 and not data["ledger"]["human_notes"]


async def test_agent_stop_while_model_is_pending():
    game, ctl = fake_game()
    started = asyncio.Event()

    async def wait(**kwargs):
        started.set()
        await asyncio.sleep(10)

    provider = SimpleNamespace(kind="gemini", decide=wait)
    task = await launch(game, ctl, provider, mode="auto_play")
    await asyncio.wait_for(started.wait(), 1)
    await ctl.dispatch(dict(type="agent_stop"))
    assert task.cancelled() and not ctl.running and not ctl.paused_agent
    assert not game.browser.frames.fast_game_capture
    game.browser.input.release.assert_awaited_once()


@pytest.mark.parametrize("change", ["scene", "pixels", "age", "risk"])
async def test_revalidate_after_provider_before_input(change, monkeypatch):
    game, ctl = fake_game()

    async def decide(**kwargs):
        if change == "pixels":
            game.color = 10
        if change == "age":
            monkeypatch.setattr(runtime, "MAX_AGE", 0)
        if change == "risk":
            game.texts.return_value = [hit("确认")]
        if change == "scene":
            game.map_ready.return_value = False
        return Decision(tool_name="move_direction", tool_args=dict(direction="w", duration_ms=300))

    task = await launch(game, ctl, SimpleNamespace(kind="openai", decide=decide), mode="auto_play")
    assert "已丢弃" in await task
    game.browser.input.key_down.assert_not_awaited()


async def test_scan_scene_hints_and_refuse_account_displacement():
    game, ctl = fake_game()
    frame = await game.frame(fresh=True)
    labels = {INTERACTION: [hit("F 对话")]}
    game.texts.side_effect = lambda roi: labels.get(roi, [])
    assert (await scan_hud(game, frame)).scene == "talk"
    game.markers.return_value = [hit("skip")]
    labels[DIALOGUE_BODY] = [hit("你好")]
    assert (await scan_hud(game, frame)).scene == "unknown"
    labels[(0.42, 0.70, 0.16, 0.10)] = [hit("向导")]
    assert (await scan_hud(game, frame)).scene == "dialogue"
    game.markers.return_value = []
    game.map_ready.return_value = False
    labels[(0.7, 0.2, 0.28, 0.5)] = [hit("环期赏令")]
    assert (await scan_hud(game, frame)).scene == "menu"
    labels[(0.2, 0.22, 0.6, 0.56)] = [hit("请输入昵称")]
    assert (await scan_hud(game, frame)).input_ready
    labels[NOTICE_REGION] = [hit("账号已在其他设备登录，此客户端被强制下线")]
    provider = fake_provider(Decision("no"))
    with pytest.raises(TaskError, match="其他设备"):
        await (await launch(game, ctl, provider))
    provider.decide.assert_not_awaited()
    game.browser.input.release.assert_awaited()
