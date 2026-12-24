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
from cloud_nte.game.agent.perception import DIALOGUE_BODY, DIALOGUE_OPTIONS, INTERACTION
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


async def launch(
    game, ctl, provider, *, goal="靠近目标", mode="suggest", steps=3, resume=False, use_som=True
):
    if resume:
        await ctl.dispatch(dict(type="agent_resume", text=goal))
    else:
        await ctl.dispatch(
            dict(type="agent_chat", text=goal, mode=mode, max_steps=steps, use_som=use_som,
                 tool_mode="classic", visual_window=1)
        )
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


async def test_change_model_during_request_uses_next_decision_without_replay(monkeypatch):
    game, ctl = fake_game()
    started, resume = asyncio.Event(), asyncio.Event()
    sent = []

    def make(profile, *, on_first):
        async def decide(**payload):
            sent.append(profile.model)
            if profile.model == "fake":
                started.set()
                await resume.wait()
                return Decision("等待一次", "wait_ms", {"ms": 250})
            assert "等待一次" in payload["prompt"] or "wait_ms" in payload["prompt"]
            return Decision("收到新现场")
        return SimpleNamespace(kind="openai", decide=decide)

    monkeypatch.setattr(runtime, "make_provider", make)
    task = await launch(game, ctl, None, mode="auto_play", use_som=False)
    await asyncio.wait_for(started.wait(), 2)
    ctl.agent_provider = AgentProfile("http://localhost:8123/v1", "second", "")
    resume.set()
    assert await task == "模型已回复"
    assert sent == ["fake", "second"]
    assert not ctl.agent_session._request_profile
    assert len([m for m in ctl.agent_session.messages if m["kind"] == "tool_result"]) == 1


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


async def direct(game, ctl, provider, mode="suggest", steps=1):
    await ctl.dispatch(
        dict(type="agent_chat", text="看前方", mode=mode, use_som=False, max_steps=steps,
             tool_mode="classic", visual_window=1)
    )
    return await ctl.agent_session.run(game, ctl.agent_request, provider=provider)


async def test_direct_visual_question_only_reads_account_notice_and_masked_frame():
    game, ctl = fake_game()
    provider = fake_provider(Decision("可见围栏"))
    assert "模型已回复" in await direct(game, ctl, provider)
    game.texts.assert_awaited_once_with(NOTICE_REGION)
    game.map_ready.assert_not_awaited()
    assert not game.browser.input.mock_calls
    sent = provider.decide.await_args.kwargs
    image = cv2.imdecode(np.frombuffer(sent["jpeg"], np.uint8), cv2.IMREAD_COLOR)
    assert image[25, 25].mean() > 200 and image[-5:].max() < 8 and image[-40, 20].max() < 8
    names = {entry["function"]["name"] for entry in sent["tools"]}
    assert not names & {
        "click_mark", "zoom_inspect", "read_hud_state", "click_text", "find_text", "check_frame_delta",
    }
    assert len(names) == 22 and {"turn_camera", "walk_to_point"} <= set(names)
    assert ctl.agent_session.progress["step"] == 1
    assert ctl.agent_session.progress["model_ms"] >= 0


async def test_direct_identifies_account_displacement_before_upload():
    game, ctl = fake_game()
    game.texts.return_value = [hit("账号已在其他设备登录，此客户端被强制下线")]
    provider = fake_provider(Decision("不应上传"))
    with pytest.raises(TaskError, match="其他设备"):
        await direct(game, ctl, provider)
    provider.decide.assert_not_awaited()


async def test_story_goal_uses_visible_shortcuts_and_continues_to_a_verified_branch():
    game, ctl = fake_game()
    game.tap = AsyncMock()
    game.markers.return_value = [hit("skip")]
    labels = {(0.42, 0.70, 0.16, 0.10): [hit("向导")], DIALOGUE_BODY: [hit("你好")]}

    def read(roi):
        if roi == DIALOGUE_OPTIONS and game.tap.await_count:
            return [hit("选择去向")]
        return labels.get(roi, [])

    game.texts.side_effect = read
    provider = fake_provider(
        Decision("核对任务「相遇」", "press_key", {"key": "j"}, first_ms=123, reasoning_tokens=0),
        Decision("查看任务消息", "press_key", {"key": "v"}),
        Decision("推进普通对白", "advance_dialogue", {"skip": False}),
        Decision("", "finish_task", dict(reason="分支", summary="看到选项，停在这里。")),
    )
    task = await launch(
        game, ctl, provider, goal="帮我玩异环自动做剧情任务，逐句推进，遇到选项停下",
        mode="auto_play", steps=None, use_som=False,
    )
    assert "已结束" in await task
    assert [c.args[0] for c in game.browser.input.hold.await_args_list] == ["j", "v"]
    game.tap.assert_awaited_once_with(0.50, 0.84, settle=0.65)
    game.map_ready.assert_not_awaited()
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert "按 j" in prompt and "按 v" in prompt and "周本是" not in prompt
    assert "可能出现对白选项" in prompt
    assert "核对任务「相遇」" in json.loads(prompt.splitlines()[-1])["ledger"]["facts"]["story_progress"]
    messages = ctl.agent_session.messages
    assert not any(m.get("pending_approval") for m in messages)
    assert next(m for m in messages if m["kind"] == "summary")["reasoning_tokens"] == 0
    assert not runtime.public_data({"reasoning_tokens": "fake-secret", "token": "fake"})
    ctl.agent_session.append("user", "goal", "新目标")
    assert "story_progress" not in ctl.agent_session.ledger.facts


async def test_direct_dialogue_without_a_dialogue_marker_never_clicks_the_scene():
    game, ctl = fake_game()
    game.tap = AsyncMock()
    provider = fake_provider(Decision("", "advance_dialogue", {}), Decision("尚未进入对白"))
    assert "已回复" in await direct(game, ctl, provider, mode="auto_play", steps=2)
    game.tap.assert_not_awaited()
    game.map_ready.assert_not_awaited()


async def test_direct_overlaps_scene_check_and_rejects_disallowed_tool():
    game, ctl = fake_game()
    seen = asyncio.Event()
    started = asyncio.Event()

    async def scene():
        seen.set()
        await started.wait()
        return False

    async def decide(**kwargs):
        assert ctl.status()["agent"]["progress"]["phase"] == "model"
        started.set()
        await seen.wait()
        return Decision(tool_name="turn_camera", tool_args=dict(dx=60, dy=0))

    game.map_ready.side_effect = scene
    provider = SimpleNamespace(kind="openai", decide=decide)
    result = await asyncio.wait_for(direct(game, ctl, provider, "copilot"), 2)
    assert "不允许" in result
    game.browser.input.move_relative.assert_not_awaited()


@pytest.mark.parametrize("mode", ["copilot", "step"])
@pytest.mark.parametrize("changed_after_scan", [False, True])
async def test_navigation_prepares_while_waiting_but_checks_again_before_input(
    mode, changed_after_scan
):
    game, ctl = fake_game()
    second_scan = asyncio.Event()

    async def recognize():
        if game.current.video_frames == 2:
            second_scan.set()
        return True

    def change():
        if changed_after_scan:
            game.color = 10

    async def decide(**kwargs):
        if mode == "copilot":
            await second_scan.wait()
            change()
        return Decision(tool_name="turn_camera", tool_args=dict(dx=10, dy=0))

    game.map_ready.side_effect = recognize
    provider = SimpleNamespace(kind="openai", decide=decide)
    async with asyncio.timeout(3):
        task = asyncio.create_task(direct(game, ctl, provider, mode))
        if mode == "step":
            request_id = await pending(ctl)
            await second_scan.wait()
            game.browser.input.move_relative.assert_not_awaited()
            change()
            await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id))
        result = await task
    assert game.map_ready.await_count == 2
    assert game.browser.input.move_relative.await_count == int(not changed_after_scan)
    if changed_after_scan:
        assert "画面变化" in result


@pytest.mark.parametrize("mode", ["auto_play", "step"])
@pytest.mark.parametrize("scene_changed", [False, True])
async def test_slow_decision_only_revalidates_approved_scene_in_step_mode(mode, scene_changed):
    game, ctl = fake_game()
    images = []
    capture = game.frame

    async def frame(fresh=False):
        f = await capture(fresh=fresh)
        images.append(f)
        return f

    def later():
        for old in images:
            old.captured_at -= 12
        if scene_changed:
            game.color = 55

    async def decide(**kwargs):
        if mode == "auto_play":
            later()
        return Decision(tool_name="turn_camera", tool_args=dict(dx=15, dy=0))

    game.frame = frame
    provider = SimpleNamespace(kind="openai", decide=decide)
    task = asyncio.create_task(direct(game, ctl, provider, mode))
    if mode == "step":
        request_id = await pending(ctl)
        card = next(item for item in ctl.agent_session.messages if item["id"] == request_id)
        assert "expires_at" not in card
        later()
        await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id))
    result = await asyncio.wait_for(task, 2)
    assert images[-1].captured_at > images[0].captured_at + 11
    discard = mode == "step" and scene_changed
    assert game.browser.input.move_relative.await_count == int(not discard)
    if discard:
        assert "旧建议已丢弃" in result


async def test_direct_steering_discards_previous_movement_before_any_input():
    game, ctl = fake_game()

    async def decide(**kwargs):
        if "改成向左" in kwargs["prompt"]:
            return Decision("已经收到")
        await ctl.dispatch(dict(type="agent_steer", text="改成向左"))
        return Decision(tool_name="move_direction", tool_args=dict(direction="w", duration_ms=300))

    provider = SimpleNamespace(kind="openai", decide=decide)
    assert "模型已回复" in await direct(game, ctl, provider, "copilot", 2)
    game.browser.input.key_down.assert_not_awaited()
    assert any("未执行上一条" in m["text"] for m in ctl.agent_session.messages)


@pytest.mark.parametrize("failure", [False, True])
async def test_direct_goal_turns_once_then_observes_and_reports_without_replay(failure):
    game, ctl = fake_game()
    provider = fake_provider(
        Decision("原地右转", "turn_camera", dict(dx=15, dy=0)),
        runtime.AgentError("模型一次返回多个工具，本步全部丢弃，未重试")
        if failure
        else Decision("看到了台阶", "finish_task", dict(reason="done", summary="看到了台阶")),
    )
    result = await direct(game, ctl, provider, "copilot", 3)
    game.browser.input.move_relative.assert_awaited_once_with(15, 0)
    assert provider.decide.await_count == 2
    before, after = [
        json.loads(call.kwargs["prompt"].splitlines()[-1])
        for call in provider.decide.await_args_list
    ]
    assert after["frame_id"] > before["frame_id"]
    assert before["step"] == 1 and after["step"] == 2 and after["max_steps"] == 3
    assert "水平 +15" in after["ledger"]["completed_steps"][-1]
    if failure:
        assert "多个工具" in result and "勿重放" in result
    else:
        assert "已结束本轮" in result and ctl.agent_session.messages[-2]["text"] == "看到了台阶"
        assert sum(m["text"] == "看到了台阶" for m in ctl.agent_session.messages) == 1


async def test_only_initial_numbered_observation_can_retry_an_idle_animation(monkeypatch):
    game, ctl = fake_game()
    changed = Mock(side_effect=[True, False, True])
    monkeypatch.setattr(runtime, "changed", changed)
    provider = fake_provider(Decision(tool_name="turn_camera", tool_args=dict(dx=60, dy=0)))
    reason = await (await launch(game, ctl, provider, mode="copilot", steps=1))
    assert "识别期间画面变化" in reason
    assert changed.call_count == 3 and provider.decide.await_count == 1
    game.browser.input.move_relative.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["idle", "slow_ocr", "small_dialog", "background", "prompt", "notice", "click"]
)
async def test_copilot_only_plain_navigation_rechecks_isolated_avatar_motion(case):
    game, ctl = fake_game()
    ctl.wait_for_approval = AsyncMock(return_value=True)
    capture = game.frame

    async def frame(fresh=False):
        current = await capture(fresh=fresh)
        if current.video_frames >= 3:
            body = slice(155, 201) if case == "small_dialog" else slice(109, 274)
            current.pixels[body, 282:345] = (
                215 if case == "slow_ocr" and current.video_frames >= 4 else 70
            )
            if case == "background":
                current.pixels[120:160, 42:180] = 50
        return current

    async def texts(region):
        if game.current.video_frames == 3 and (
            (case == "prompt" and region == INTERACTION)
            or (case == "notice" and region == NOTICE_REGION)
        ):
            return [hit("确认")]
        return []

    game.frame = frame
    game.texts.side_effect = texts
    if case == "click":
        decision = Decision(tool_name="click_point", tool_args=dict(x=0.4, y=0.5))
    else:
        decision = Decision(tool_name="turn_camera", tool_args=dict(dx=15, dy=0))
    provider = fake_provider(decision)
    reason = await direct(game, ctl, provider, "copilot")
    assert provider.decide.await_count == 1
    game.browser.page.mouse.down.assert_not_awaited()
    if case in {"idle", "slow_ocr"}:
        game.browser.input.move_relative.assert_awaited_once_with(15, 0)
        assert sum(c.args == (NOTICE_REGION,) for c in game.texts.await_args_list) >= 3
    else:
        game.browser.input.move_relative.assert_not_awaited()
        assert "画面变化" in reason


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
async def test_sensitive_copilot_asks_and_binds_one_approval(approved):
    game, ctl = fake_game()
    game.texts.side_effect = lambda roi: [hit("确认购买")] if roi == (0.2, 0.22, 0.6, 0.56) else []
    provider = fake_provider(
        Decision(tool_name="press_key", tool_args=dict(key="q")), Decision("停止")
    )
    task = await launch(game, ctl, provider, mode="copilot")
    request_id = await pending(ctl)
    card = ctl.agent_session.messages[-1]
    assert (
        card["kind"] == "approval_request"
        and "敏感" in card["text"]
        and card["tool_args"] == {"key": "q", "hold_ms": 80, "modifier": None}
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


async def test_accept_one_goal_during_idle_check_then_run_only_after_completion():
    game, ctl = fake_game()
    parked = ctl.start_step(asyncio.sleep(0), "检查停留画面", checking_idle=True)
    goal = dict(type="agent_chat", text="看前方", mode="auto_play")
    assert await ctl.dispatch(goal)
    assert ctl.task is parked and ctl.agent_request.goal == "看前方"
    for op in [goal, dict(type="agent_clear"), dict(type="schedule")]:
        with pytest.raises(ValueError):
            await ctl.dispatch(op)
    assert await parked is None
    ctl.complete(parked)
    provider = fake_provider(Decision("前方是道路"))
    assert "回复" in await ctl.start_step(
        ctl.agent_session.run(game, ctl.agent_request, provider=provider), "Agent"
    )
    provider.decide.assert_awaited_once()


async def test_stop_reserved_goal_does_not_cancel_parking_or_admit_normal_workflows():
    _, ctl = fake_game()
    parked = ctl.start_step(asyncio.sleep(0), "检查停留画面", checking_idle=True)
    goal = dict(type="agent_chat", text="看前方", mode="auto_play")
    assert await ctl.dispatch(goal)
    assert await ctl.dispatch(dict(type="agent_stop"))
    assert not ctl.agent_request and not ctl.running
    assert await parked is None
    ctl.complete(parked)
    actual_step = ctl.start_step(asyncio.sleep(0), "运行编排")
    with pytest.raises(ValueError):
        await ctl.dispatch(goal)
    await actual_step
    ctl.complete(actual_step)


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


@pytest.mark.parametrize("change", ["scene", "pixels", "risk"])
async def test_numbered_structured_skill_revalidates_after_provider_before_input(change):
    game, ctl = fake_game()

    async def decide(**kwargs):
        if change == "pixels":
            game.color = 10
        if change == "risk":
            game.texts.return_value = [hit("确认")]
        if change == "scene":
            game.map_ready.return_value = False
        return Decision(tool_name="open_weekly_list", tool_args={})

    game.guide = AsyncMock()
    task = await launch(game, ctl, SimpleNamespace(kind="openai", decide=decide), mode="auto_play")
    assert "已丢弃" in await task
    game.guide.assert_not_awaited()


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


async def test_default_sends_one_native_masked_frame_no_zoom_or_mark():
    game, ctl = fake_game()
    native = np.full((1080, 1920, 3), 171, np.uint8)
    native[853:, :442] = native[1026:] = 255
    game.frame = AsyncMock(
        return_value=GameFrame(native, b"", 1920, 1080, time.monotonic(), video_frames=1)
    )
    await ctl.dispatch(dict(type="agent_chat", text="右上角有什么？"))
    assert not ctl.agent_request.use_som
    provider = fake_provider(Decision(tool_name="zoom_inspect", tool_args={"x": 0.5}))
    assert "完整画面" in await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    sent = provider.decide.await_args.kwargs
    assert not sent.get("extra_images")
    assert {"click_mark", "zoom_inspect"}.isdisjoint(t["function"]["name"] for t in sent["tools"])
    image = cv2.imdecode(np.frombuffer(sent["jpeg"], np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == native.shape
    assert image[20, -20].mean() >= 165
    assert image[-16:].max() < 6 and image[-180, :390].max() < 6
    assert native[-1].min() == 255
    assert not ctl.overlay and provider.decide.await_count == 1


@pytest.mark.parametrize("mode", ["suggest", "step", "auto_play"])
async def test_weekly_list_goal_uses_local_guide_with_receipt_and_no_claim(mode):
    from cloud_nte.game.common.visual import GUIDE_DOMAIN_TABS

    game, ctl = fake_game()
    provider = fake_provider()
    game.guide = AsyncMock()
    game.click_text = AsyncMock()
    game.capture_evidence = AsyncMock()
    game.texts.side_effect = lambda region, **kw: (
        [hit("本周领取奖励次数"), hit("2/3")] if region == (0.41, 0.195, 0.3, 0.065) else []
    )
    task = await launch(
        game, ctl, provider, goal="帮我打开周本的那个列表", mode=mode, use_som=False
    )
    if mode == "step":
        request_id = await pending(ctl)
        game.guide.assert_not_awaited()
        await ctl.dispatch(dict(type="agent_approval", approved=True, approval_id=request_id))
    result = await task
    provider.decide.assert_not_awaited()
    if mode == "suggest":
        assert "模型已回复" in result
        game.guide.assert_not_awaited()
        game.click_text.assert_not_awaited()
        return
    assert "已核实" in result
    game.guide.assert_awaited_once_with("domains")
    game.click_text.assert_awaited_once_with("异象巡礼", GUIDE_DOMAIN_TABS)
    entries = ctl.agent_session.messages
    assert any(m["kind"] == "progress" for m in entries)
    (receipt,) = [m for m in entries if m["kind"] == "tool_result"]
    assert receipt["tool_result"]["data"] == dict(weekly_remaining=2, verified=True)
    assert "2/3" in receipt["text"]


@pytest.mark.parametrize(
    "goal", ["不要打开周本", "怎么看周本？", "打开周本后挑战", "查看周本并领取"]
)
async def test_other_goals_do_not_trigger_a_weekly_shortcut(goal):
    game, ctl = fake_game()
    provider = fake_provider(Decision("我会先核对画面。"))
    await (await launch(game, ctl, provider, goal=goal, mode="auto_play"))
    provider.decide.assert_awaited_once()
    assert "异环" in provider.decide.await_args.kwargs["prompt"]
    assert not any(m.get("tool_name") for m in ctl.agent_session.messages)


async def test_motion_feedback_reuses_the_next_full_frame_without_extra_tool_calls():
    game, ctl = fake_game()
    texture = np.random.default_rng(39).integers(0, 255, (360, 640, 3), dtype=np.uint8)
    capture = game.frame

    async def frame(fresh=False):
        current = await capture(fresh=fresh)
        current.pixels[:] = np.roll(
            texture, 6 if game.browser.input.move_relative.called else 0, axis=1
        )
        return current

    game.frame = frame
    provider = fake_provider(
        Decision(tool_name="turn_camera", tool_args=dict(dx=10, dy=0)), Decision("已看到新画面")
    )
    await direct(game, ctl, provider, "auto_play", 2)
    assert provider.decide.await_count == 2
    assert "两侧背景已变化" in provider.decide.await_args.kwargs["prompt"]
    game.browser.input.move_relative.assert_awaited_once()


async def test_motion_feedback_ignores_idle_character_and_unknown_or_changed_scenes():
    game, _ = fake_game()
    left, right = await game.frame(fresh=True), await game.frame(fresh=True)
    assert not runtime.background_motion(left, right)
    left.pixels[:] = np.random.default_rng(7).integers(0, 255, left.pixels.shape, dtype=np.uint8)
    right.pixels[:] = left.pixels
    right.pixels[:, 245:395] = 0
    assert "基本没动" in runtime.background_motion(left, right)
    right.pixels[:] = 0
    assert not runtime.background_motion(left, right)
