"""Exercise animation, handoff and long goals without a real provider or account."""

import asyncio
import json
import time
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.agent import runtime
from cloud_nte.game.agent.perception import INTERACTION
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import GUIDE_DOMAIN_TABS, GUIDE_TITLE, GameFrame, TextHit
from cloud_nte.game.inspection.pause import PHONE_REGION
from cloud_nte.runtime.browser import TaskError
from tests.test_agent_session import direct, fake_game, fake_provider, hit, launch, pending


def phone_game(change=""):
    game, ctl = fake_game()
    capture = game.frame
    game.map_ready.return_value = False
    game.find = AsyncMock(return_value=hit("环期赏令"))
    game.guide = AsyncMock()
    game.click_text = AsyncMock()
    game.capture_evidence = AsyncMock()
    ctl.agent_session.on_input = Mock()

    async def frame(fresh=False):
        current = await capture(fresh=fresh)
        n = current.video_frames
        if change == "small_dialog":
            if n >= 3:
                current.pixels[156:198, 235:408] = 62
        else:
            # Animated torso intersects both the notice and prompt crops. No
            # pair of successive verification frames is pixel-stable.
            current.pixels[95:285, 245:386] = 120 if n % 2 else 220
        if change == "icon" and n >= 3:
            current.pixels[142:176, 465:493] = 15
        return current

    def labels(region, **kwargs):
        n = game.current.video_frames
        if region == (0.41, 0.195, 0.3, 0.065):
            return [hit("本周领取奖励次数"), hit("1/3")]
        if game.guide.called or (change == "guide" and n >= 2):
            return [hit("探索指南")] if region == GUIDE_TITLE else []
        if region == PHONE_REGION:
            return [hit("环期赏令"), hit("商城")]
        if region == NOTICE_REGION:
            if n >= 3 and change == "account":
                return [hit("账号已在其他设备登录，此客户端被强制下线")]
            if n >= 3 and change == "prompt":
                return [hit("确认购买")]
            return [TextHit("商", 0.95, 0.743, 0.49, 0.015, 0.03)]
        if region == INTERACTION:
            return [TextHit("商城活动", 0.98, 0.75, 0.49, 0.035, 0.03)]
        return []

    game.frame = frame
    game.texts.side_effect = labels
    return game, ctl


@pytest.mark.parametrize("key", ["Escape", "F1"])
@pytest.mark.parametrize("mode", ["auto_play", "copilot"])
async def test_confirmed_phone_ignores_animated_character_and_icon_text(key, mode):
    game, ctl = phone_game()
    ctl.wait_for_approval = AsyncMock(return_value=True)
    await direct(game, ctl, fake_provider(Decision("打开", "press_key", {"key": key})), mode)
    game.browser.input.hold.assert_awaited_once_with(key, 0.08)
    ctl.agent_session.on_input.assert_called_once()
    if mode == "auto_play":
        ctl.wait_for_approval.assert_not_awaited()
        assert all(c.args == (NOTICE_REGION,) for c in game.texts.await_args_list)
        return
    assert ctl.agent_session.ledger.facts["recent_scenes"] == ["phone"]
    assert ctl.agent_session.ledger.facts["hud"] == {"scene": "menu", "menu": "phone"}


@pytest.mark.parametrize("compound", [True, False])
async def test_phone_to_weekly_list_is_local_for_single_goal_and_resumes_compound_goal(compound):
    game, ctl = phone_game()
    provider = fake_provider(
        Decision("先打开周本", "open_weekly_list"),
        Decision("", "finish_task", dict(reason="done", summary="看到了周本")),
    )
    goal = "打开周本后帮我看新首领" if compound else "打开周本"
    result = await (
        await launch(game, ctl, provider, mode="auto_play", goal=goal, steps=None, use_som=False)
    )
    game.guide.assert_awaited_once_with("domains")
    game.click_text.assert_awaited_once_with("异象巡礼", GUIDE_DOMAIN_TABS)
    ctl.agent_session.on_input.assert_called_once()
    if compound:
        assert "已结束本轮" in result and provider.decide.await_count == 2
        assert "1/3" in provider.decide.await_args.kwargs["prompt"]
        assert ctl.agent_session.ledger.facts["recent_scenes"] == ["phone", "guide"]
    else:
        provider.decide.assert_not_awaited()
        assert "已核实" in result


@pytest.mark.parametrize(
    "change, reason",
    [
        ("guide", "切换到探索指南"),
        ("icon", "手机菜单"),
        ("small_dialog", "中央提示区"),
        ("prompt", "提示文字"),
        ("account", "其他设备"),
    ],
)
async def test_copilot_checks_changed_phone_or_notice_before_input(change, reason):
    game, ctl = phone_game(change)
    ctl.wait_for_approval = AsyncMock(return_value=True)
    provider = fake_provider(Decision("打开", "press_key", {"key": "Escape"}))
    if change == "account":
        with pytest.raises(TaskError, match=reason):
            await direct(game, ctl, provider, "copilot")
    else:
        assert reason in await direct(game, ctl, provider, "copilot")
        event = next(m for m in ctl.agent_session.messages if m["kind"] == "interrupted")
        assert "未发送输入" in event["text"] and reason in event["text"]
    game.browser.input.hold.assert_not_awaited()
    ctl.agent_session.on_input.assert_not_called()


async def test_continuous_yolo_sends_key_once_across_a_cut_then_observes():
    game, ctl = phone_game("guide")
    capture = game.frame

    async def change_menu(fresh=False):
        current = await capture(fresh=fresh)
        if current.video_frames >= 2:
            current.pixels[:] = 45
        return current

    game.frame = change_menu
    provider = fake_provider(
        Decision("收起手机", "press_key", {"key": "Escape"}),
        Decision("看到探索指南", "finish_task", {"reason": "done", "summary": "探索指南已打开"}),
    )
    assert "已结束本轮" in await direct(game, ctl, provider, "auto_play", steps=None)
    assert provider.decide.await_count == 2
    sent = provider.decide.await_args.kwargs
    assert "已短按 Escape" in sent["prompt"] and "旧建议已丢弃" not in sent["prompt"]
    assert json.loads(sent["prompt"].splitlines()[-1])["frame_id"] > 2
    game.browser.input.hold.assert_awaited_once_with("Escape", 0.08)
    ctl.agent_session.on_input.assert_called_once()


async def test_continuous_goal_bounds_messages_and_images_while_preserving_progress():
    game, ctl = fake_game()
    steps = 85
    decisions = [
        Decision(
            "观察",
            "highlight_region",
            dict(x=i / 100, y=0.1, w=0.1, h=0.1, label=f"目标{i}"),
            input_tokens=456,
        )
        for i in range(steps)
    ]
    provider = fake_provider(*decisions, Decision("全部完成"))
    async with asyncio.timeout(20):
        result = await direct(game, ctl, provider, "auto_play", steps=None)
    assert result == "模型已回复" and provider.decide.await_count == steps + 1
    session = ctl.agent_session
    assert len(session.messages) == runtime.MAX_MESSAGES
    assert session.messages[0]["id"] > 1
    assert session.usage == dict(calls=86, pictures=86, input_tokens=steps * 456, reported=steps)
    for call in provider.decide.await_args_list:
        assert call.kwargs["jpeg"] and not call.kwargs.get("extra_images")
    payload = json.loads(provider.decide.await_args.kwargs["prompt"].splitlines()[-1])
    assert payload["step"] == 86 and payload["max_steps"] is None and payload["goal"] == "看前方"
    assert payload["ledger"]["completed_count"] == steps
    assert len(payload["recent_history"]) == 10
    assert len(payload["ledger"]["completed_steps"]) <= 6
    assert "jpeg" not in str(session.messages) and "image_url" not in str(payload)


async def test_compact_vision_sends_masked_full_frame_and_keeps_native_local_frame():
    game, ctl = fake_game()
    native = np.full((1080, 1920, 3), 197, np.uint8)
    game.frame = AsyncMock(
        return_value=GameFrame(native, b"", 1920, 1080, time.monotonic(), video_frames=1)
    )
    await ctl.dispatch(dict(type="agent_chat", text="看看主界面", compact_vision=True))
    provider = fake_provider(Decision("看到了"))
    await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    sent = provider.decide.await_args.kwargs
    image = cv2.imdecode(np.frombuffer(sent["jpeg"], np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == (720, 1280, 3)
    assert image[10, -10].min() > 180 and image[-10:].max() < 10 and image[-85, 20].max() < 10
    assert native.min() == 197 and not sent.get("extra_images")


async def test_continuous_goal_stops_on_takeover_and_keeps_vision_settings():
    game, ctl = fake_game()
    await ctl.dispatch(
        dict(type="agent_chat", text="看周围", mode="step", max_steps=None, compact_vision=True)
    )
    provider = fake_provider(Decision("移动", "press_key", {"key": "m"}))
    task = ctl.start_step(
        ctl.agent_session.run(game, ctl.agent_request, provider=provider), "Agent"
    )
    await pending(ctl)
    await ctl.dispatch(dict(type="emergency"))
    await asyncio.gather(task, return_exceptions=True)
    assert (
        ctl.paused_agent and ctl.paused_agent.compact_vision and ctl.paused_agent.max_steps is None
    )
    assert ctl.status()["agent_compact_vision"] and ctl.status()["agent_max_steps"] is None
    game.browser.input.hold.assert_not_awaited()
    game.browser.input.release.assert_awaited()


@pytest.mark.parametrize("compact", [False, True])
async def test_yolo_travel_uses_direct_frames_without_hud_or_approval(compact, monkeypatch):
    game, ctl = fake_game()
    ctl.wait_for_approval = AsyncMock(side_effect=AssertionError("YOLO 不等待审批"))
    game.scroll = AsyncMock()
    game.drag = AsyncMock()
    scan = AsyncMock(side_effect=AssertionError("普通输入不应串行识别 HUD"))
    monkeypatch.setattr(runtime, "scan_hud", scan)
    # The map panel and the center crop return different parts of the label.
    game.texts.side_effect = lambda region: [hit("本周领取奖")] if region != NOTICE_REGION else []
    provider = fake_provider(
        Decision("前往", "click_point", {"x": 0.909, "y": 0.726}),
        Decision("追踪", "click_point", {"x": 0.861, "y": 0.888}),
        Decision("地图", "scroll", {"direction": "up", "x": 0.45, "y": 0.5}),
        Decision("平移", "drag", {"start_x": 0.5, "start_y": 0.6, "end_x": 0.5, "end_y": 0.4}),
        Decision("返回", "press_key", {"key": "Escape"}),
        Decision("走路", "move_direction", {"direction": "w", "duration_ms": 350}),
        Decision("结束", "finish_task", {"reason": "done", "summary": "已确认"}),
    )
    await ctl.dispatch(
        dict(type="agent_chat", tool_mode="classic", visual_window=1, text="找到审判官并前往", compact_vision=compact, mode="auto_play")
    )
    result = await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    assert "已结束本轮" in result
    assert game.browser.page.mouse.down.await_count == 2
    assert game.scroll.await_count == game.drag.await_count == 1
    for request in provider.decide.await_args_list:
        payload = json.loads(request.kwargs["prompt"].splitlines()[-1])
        assert "hud" not in payload and "som" not in payload
        assert not {"hud", "recent_scenes", "som"} & payload["ledger"]["facts"].keys()
        assert request.kwargs["jpeg"] and not request.kwargs.get("extra_images")
        assert "read_hud_state" not in str(request.kwargs["tools"])
    assert game.browser.input.hold.await_count == game.browser.input.key_down.await_count == 1
    assert all(call.args == (NOTICE_REGION,) for call in game.texts.await_args_list)
    scan.assert_not_awaited()
    ctl.wait_for_approval.assert_not_awaited()
    assert not any(m["kind"] == "approval_request" for m in ctl.agent_session.messages)


@pytest.mark.parametrize("change", ["account", "stale", "target", "motion", "cut", "blackout"])
async def test_yolo_requires_live_video_but_never_a_pixel_match(change):
    game, ctl = fake_game()
    capture = game.frame

    async def fresh(fresh=False):
        frame = await capture(fresh=fresh)
        if frame.video_frames == 2:
            if change == "account":
                game.texts.return_value = [hit("账号已在其他设备登录，此客户端被强制下线")]
            elif change == "stale":
                frame.stale = True
            elif change == "target":
                frame.pixels[300:340, 515:590] = 20
            elif change in {"cut", "blackout"}:
                frame.pixels[:] = 50 if change == "cut" else 0
            else:
                frame.pixels[48:314, 260:338] = 28
        return frame

    game.frame = fresh
    p = fake_provider(Decision("追踪", "click_point", {"x": 0.861, "y": 0.888}))
    if change == "account":
        with pytest.raises(TaskError, match="其他设备"):
            await direct(game, ctl, p, "auto_play")
    else:
        reason = await direct(game, ctl, p, "auto_play")
        if change == "blackout":
            assert "正在加载" in reason
        if change == "stale":
            assert "视频帧" in reason
    assert game.browser.page.mouse.down.await_count == int(change in {"motion", "target", "cut"})


async def test_yolo_model_question_is_a_terminal_report_without_modal():
    game, ctl = fake_game()
    provider = fake_provider(Decision("", "ask_human", {"question": "允许点击追踪吗？"}))
    async with asyncio.timeout(1):
        reason = await direct(game, ctl, provider, "auto_play", steps=None)
    assert "本轮已结束" in reason
    assert ctl.agent_session.messages[-2]["text"].endswith("允许点击追踪吗？")
    assert not ctl.approval and not ctl.approval_id
    assert not any(m.get("pending_approval") for m in ctl.agent_session.messages)


async def test_yolo_manual_stop_cancels_continuous_move_and_releases():
    game, ctl = fake_game()
    pressed = asyncio.Event()
    game.browser.input.key_down.side_effect = lambda _: pressed.set()
    provider = fake_provider(
        Decision("前进", "move_direction", {"direction": "w", "duration_ms": 3000})
    )
    task = await launch(game, ctl, provider, mode="auto_play", use_som=False, steps=None)
    await asyncio.wait_for(pressed.wait(), 1)
    await ctl.dispatch({"type": "emergency"})
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and ctl.paused_agent and not ctl.approval
    game.browser.input.release.assert_awaited()
    assert provider.decide.await_count == 1
