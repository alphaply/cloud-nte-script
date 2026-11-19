from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte import tasks
from cloud_nte.browser import TaskError


@pytest.fixture
def navigation(monkeypatch):
    state = SimpleNamespace(now=0.0, clicks=0, ready_after=2, title=True, challenge=False)

    class Clock:
        @staticmethod
        def monotonic():
            return state.now

        @staticmethod
        def perf_counter():
            return state.now

    async def sleep(seconds):
        state.now += seconds

    async def click(*args, **kwargs):
        state.clicks += 1

    async def identity(*args):
        if state.challenge:
            raise TaskError("verification_required", "请人工接管", "waiting_login")

    class FakeVision:
        def __init__(self, *_):
            pass

        @staticmethod
        def decode(_):
            return SimpleNamespace(shape=(1080, 1920, 3))

        @staticmethod
        def text(frame, roi):
            ready = state.clicks >= state.ready_after
            if roi[1] == 0:
                texts = ["ESC", "F1", "F2", "F3"] if ready else []
            elif roi[1] == 972:
                texts = ["20000/20000"] if ready else []
            elif getattr(state, "update_failures", 0) > state.clicks:
                return {
                    "texts": ["更新失败，请重新尝试", "重试"],
                    "boxes": [
                        [[200, 180], [600, 180], [600, 220], [200, 220]],
                        [[300, 350], [400, 350], [400, 400], [300, 400]],
                    ],
                    "scores": [0.99, 0.99],
                    "latency_ms": 1,
                }
            else:
                texts = ["进入游戏"] if state.title else []
            return {
                "texts": texts,
                "boxes": [[[250, 110], [390, 110], [390, 140], [250, 140]]],
                "scores": [0.99],
                "latency_ms": 1,
            }

    monkeypatch.setattr(tasks, "time", Clock)
    monkeypatch.setattr(tasks.asyncio, "sleep", sleep)
    monkeypatch.setattr(tasks, "Vision", FakeVision)
    monkeypatch.setattr(tasks.CloudSite, "require_identity", identity)
    from cloud_nte.game.visual import VisualGame

    monkeypatch.setattr(VisualGame, "dismiss_reward", AsyncMock(return_value=False))
    page = SimpleNamespace(
        mouse=SimpleNamespace(click=AsyncMock(side_effect=click)),
        bring_to_front=AsyncMock(),
        locator=Mock(
            return_value=SimpleNamespace(
                bounding_box=AsyncMock(return_value={"x": 0, "y": 0, "width": 1920, "height": 1080})
            )
        ),
    )
    browser = SimpleNamespace(
        chrome=Path("runtime/chrome/chrome.exe"),
        page=page,
        frames=SimpleNamespace(capture=AsyncMock(return_value=b"frame")),
    )
    return state, tasks.TaskContext(browser, "12345", Mock(), Mock())


async def test_title_click_retries_when_first_click_did_not_enter(navigation):
    state, ctx = navigation
    await tasks.enter_world(ctx)
    assert state.clicks == 2
    assert state.now >= 8
    assert any("进入游戏完成" in call.args[0] for call in ctx.log.call_args_list)


async def test_known_cloud_update_dialog_retries_then_enters(navigation):
    state, ctx = navigation
    state.update_failures = 1
    await tasks.enter_world(ctx)
    assert state.clicks == 2
    assert any("更新失败，已重试" in call.args[0] for call in ctx.log.call_args_list)


async def test_cloud_update_retries_are_bounded(navigation):
    state, ctx = navigation
    state.update_failures, state.ready_after = 100, 100
    with pytest.raises(TaskError) as error:
        await tasks.enter_world(ctx)
    assert error.value.code == "cloud_update_failed"
    assert state.clicks == 2


async def test_title_click_is_bounded_and_never_reports_unconfirmed_map(navigation):
    state, ctx = navigation
    state.ready_after = 100
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert raised.value.code == "world_load_timeout"
    assert state.clicks == 3


async def test_already_in_map_does_not_click_title_coordinates(navigation):
    state, ctx = navigation
    state.ready_after = 0
    await tasks.enter_world(ctx)
    assert state.clicks == 0


async def test_journaled_heist_resume_does_not_wait_for_world_only_hotkeys(navigation, monkeypatch):
    from cloud_nte.game import combat_hud
    from cloud_nte.game.heist_routes import vision

    state, ctx = navigation
    state.title, state.ready_after = False, 100
    ctx.account_state = {"party_recovery": {"original": {"slot": 5}}}
    monkeypatch.setattr(vision, "on_screen", Mock(return_value=True))
    monkeypatch.setattr(combat_hud, "reference_frame", lambda pixels: pixels)
    monkeypatch.setattr(combat_hud, "portrait_state", lambda pixels: (3, (), ()))
    await tasks.enter_world(ctx)
    assert state.clicks == 0
    assert any("中断后的粉爪" in call.args[0] for call in ctx.log.call_args_list)


async def test_verification_interrupts_title_navigation(navigation):
    state, ctx = navigation
    state.challenge = True
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert raised.value.status == "waiting_login"
    assert state.clicks == 0


async def test_login_permit_is_handled_before_waiting_for_first_hud(navigation, monkeypatch):
    from cloud_nte.game.visual import VisualGame

    state, ctx = navigation
    state.title = False

    overlays = []

    async def permit(game, *, fresh):
        assert game.current.data == b"frame"
        assert fresh is False
        overlays.append("permit" if not overlays else "obtained_items")
        if len(overlays) == 2:
            state.ready_after = 0
        return True

    monkeypatch.setattr(VisualGame, "dismiss_reward", permit)
    await tasks.enter_world(ctx)
    assert state.clicks == 0
    assert overlays == ["permit", "obtained_items"]


async def test_login_overlay_extensions_do_not_reset_the_entry_deadline(navigation, monkeypatch):
    from cloud_nte.game.visual import VisualGame

    state, ctx = navigation
    state.ready_after = 100
    state.title = False
    count = 0

    async def overlay(game, **kwargs):
        nonlocal count
        count += 1
        state.now += 5
        # Alternate title OCR and overlays to exercise both clocks.
        return count % 2 == 0

    monkeypatch.setattr(VisualGame, "dismiss_reward", overlay)
    with pytest.raises(TaskError):
        await tasks.enter_world(ctx)
    assert state.now <= 127
