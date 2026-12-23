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
async def test_confirmed_phone_ignores_animated_character_and_icon_text(key):
    game, ctl = phone_game()
    await direct(game, ctl, fake_provider(Decision("打开", "press_key", {"key": key})), "auto_play")
    game.browser.input.hold.assert_awaited_once_with(key, 0.08)
    ctl.agent_session.on_input.assert_called_once()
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
async def test_animation_never_authorizes_a_changed_phone_or_notice(change, reason):
    game, ctl = phone_game(change)
    provider = fake_provider(Decision("打开", "press_key", {"key": "Escape"}))
    if change == "account":
        with pytest.raises(TaskError, match=reason):
            await direct(game, ctl, provider, "auto_play")
    else:
        assert reason in await direct(game, ctl, provider, "auto_play")
        event = next(m for m in ctl.agent_session.messages if m["kind"] == "interrupted")
        assert "未发送输入" in event["text"] and reason in event["text"]
    game.browser.input.hold.assert_not_awaited()
    ctl.agent_session.on_input.assert_not_called()


async def test_continuous_yolo_replans_after_real_menu_change_without_replaying_escape():
    game, ctl = phone_game("guide")
    provider = fake_provider(
        Decision("收起手机", "press_key", {"key": "Escape"}),
        Decision("看到探索指南", "finish_task", {"reason": "done", "summary": "探索指南已打开"}),
    )
    assert "已结束本轮" in await direct(game, ctl, provider, "auto_play", steps=None)
    assert provider.decide.await_count == 2
    sent = provider.decide.await_args.kwargs
    assert "切换到探索指南" in sent["prompt"] and "未发送输入" in sent["prompt"]
    assert json.loads(sent["prompt"].splitlines()[-1])["hud"]["frame_id"] > 2
    game.browser.input.hold.assert_not_awaited()
    ctl.agent_session.on_input.assert_not_called()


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
