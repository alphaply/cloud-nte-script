from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common import exit_dialog, visual
from cloud_nte.game.common.exit_dialog import ExitDialog, exit_controls
from cloud_nte.game.common.visual import TextHit, VisualGame
from cloud_nte.game.modules.stamina import hunter_combat
from cloud_nte.game.modules.volleyball import task as volleyball
from cloud_nte.runtime.browser import TaskError


def hits(body="是否退出异象空间？"):
    return [
        TextHit(body, .99, .5, .48, .14, .03),
        TextHit("取消", .99, .395, .66, .04, .03),
        TextHit("确认", .99, .603, .66, .04, .03),
    ]


@pytest.mark.parametrize("body,match,recognized", [
    ("是否退出异象空间？", False, True),
    ("是否退出当前比赛？", True, True),
    ("是否退出当前比赛？", False, False),
    ("确认退出挑战？", True, False),
    ("领取奖励", False, False),
    ("是否跳过？", True, False),
    ("确认退出", False, False),
])
def test_exit_requires_the_requested_activity(body, match, recognized):
    texts = hits(body)
    assert exit_controls(texts, match=match) == (recognized, texts[-1] if recognized else None)


def test_incomplete_or_ambiguous_dialog_waits_without_clicking():
    texts = hits()
    assert exit_controls(texts[:-1]) == (True, None)
    assert exit_controls([*texts, texts[-1]]) == (True, None)
    assert exit_controls([*texts[:-1], TextHit("确认", .99, .39, .66, .04, .03)]) == (True, None)


def replay(monkeypatch, scenes):
    now = 0.

    def advance():
        return now

    async def sleep(_):
        nonlocal now
        now += 3.5

    for module in (exit_dialog, visual):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=advance))
    monkeypatch.setattr(visual, "asyncio", SimpleNamespace(sleep=sleep))
    frames = iter(scenes)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), tap=AsyncMock(), find=AsyncMock(return_value=None))

    async def texts(region, *, fresh):
        if region == hunter_combat.REVIVE_REGION:
            assert not fresh  # Check the same frame for a revive dialog.
            return []
        assert region == exit_dialog.EXIT_REGION and fresh
        serial, body = next(frames)
        game.current = SimpleNamespace(video_frames=serial, world=body == "world", pixels=body)
        return hits(body) if body else []

    game.texts = texts
    game.map_ready = AsyncMock(side_effect=lambda: game.current.world)
    return game


@pytest.mark.asyncio
async def test_wait_map_rechecks_a_missed_click_on_new_video_only(monkeypatch):
    prompt = "是否退出异象空间？"
    game = replay(monkeypatch, [(1, prompt), (1, prompt), (2, prompt), (3, ""), (4, "world")])
    await VisualGame.wait_map(game, exit_dialog=ExitDialog())
    assert game.tap.await_args_list == [call(.603, .66, settle=.6)] * 2
    assert game.map_ready.await_count == 2


@pytest.mark.asyncio
async def test_wait_map_reports_persistent_dialog_without_a_fourth_click(monkeypatch):
    game = replay(monkeypatch, [(serial, "退出挑战") for serial in range(4)])
    with pytest.raises(TaskError) as caught:
        await VisualGame.wait_map(game, exit_dialog=ExitDialog())
    assert caught.value.code == "exit_dialog_stalled"
    assert game.tap.await_count == 3
    game.map_ready.assert_not_awaited()


@pytest.mark.asyncio
async def test_volleyball_waits_for_late_exit_dialog_and_world(monkeypatch):
    game = replay(monkeypatch, [(1, ""), (2, "是否退出比赛？"), (3, "是否退出比赛？"), (4, "world")])
    monkeypatch.setattr(volleyball, "markers", lambda pixels, name: pixels == "court" and name == "exit_1")
    monkeypatch.setattr(volleyball, "asyncio", visual.asyncio)
    monkeypatch.setattr(volleyball, "time", visual.time)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels="court"))
    game.find = AsyncMock(return_value=None)
    game.press = AsyncMock()
    await volleyball.return_from_match(game, "minutes")
    game.press.assert_awaited_once_with("Escape")
    assert game.tap.await_count == 2
    assert game.current.world


@pytest.mark.asyncio
async def test_hunter_direct_return_during_loading_does_not_send_escape(monkeypatch):
    # Stay on loading screens beyond the five-second Escape fallback.
    game = replay(monkeypatch, [(1, "arena"), (2, ""), (3, ""), (4, "world")])
    monkeypatch.setattr(hunter_combat, "_switch_for_exit", AsyncMock(return_value=False))
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda frame: frame.pixels == "arena")
    monkeypatch.setattr(hunter_combat, "time", visual.time)
    monkeypatch.setattr(hunter_combat, "asyncio", visual.asyncio)
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels="arena"))
    controls = SimpleNamespace(release=AsyncMock(), key_down=AsyncMock(), key_up=AsyncMock())
    game.browser = SimpleNamespace(input=controls)
    game.press = AsyncMock()
    await hunter_combat.leave_hunter_arena(game)
    game.tap.assert_awaited_once_with(74 / 1920, 49 / 1080)
    controls.key_down.assert_awaited_once_with("Alt")
    controls.key_up.assert_awaited_once_with("Alt")
    game.press.assert_not_awaited()
    assert game.map_ready.await_count == 3
    assert game.current.world
