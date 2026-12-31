from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.orchestration import browser_tasks, tasks
from cloud_nte.runtime.browser import TaskError


async def test_gift_entry_is_not_read_until_phone_menu_is_confirmed():
    from cloud_nte.game.common.visual import VisualGame
    from cloud_nte.game.modules.gifts.gifts import open_gifts

    game = object.__new__(VisualGame)
    game.find = AsyncMock(return_value=None)
    game.ensure_map, game.press, game.tap, game.texts = (AsyncMock() for _ in range(4))
    game.wait_text = AsyncMock(side_effect=TaskError("game_page_not_recognized", "环期赏令"))
    with pytest.raises(TaskError, match="环期赏令"):
        await open_gifts(game)
    game.press.assert_awaited_once_with("Escape")
    game.texts.assert_not_awaited()
    game.tap.assert_not_awaited()


@pytest.fixture
def navigation(monkeypatch):
    state = SimpleNamespace(
        now=0.0, clicks=0, ready_after=2, map_ready_at=0, title=True, title_visible_at=0,
        title_ocr_delay=0, loading=False,
        hide_title_on_click=False, first_click_at=None, challenge=False, ocr_before_click=[],
    )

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
        if state.first_click_at is None:
            state.first_click_at = state.now
        state.clicks += 1

    async def identity(*args):
        if state.challenge:
            raise TaskError("verification_required", "请人工接管", "waiting_login")

    async def video_status(*args):
        return {"current_time": state.now, "frames": int(state.now * 60)}

    class FakeVision:
        def __init__(self, *_, **kwargs):
            pass

        @staticmethod
        def decode(_):
            return SimpleNamespace(shape=(1080, 1920, 3))

        @staticmethod
        def text(frame, roi):
            if not state.clicks:
                state.ocr_before_click.append(roi)
            ready = state.clicks >= state.ready_after and state.now >= state.map_ready_at
            if roi[1] == 0:
                texts = ["ESC", "F1", "F2", "F3"] if ready else []
            elif roi[1] == 972:
                texts = ["20000/20000"] if ready else []
            elif roi[0] == 1756:
                texts = ["0%"] if state.loading and state.clicks and not ready else []
            elif getattr(state, "maintenance_after", None) == state.clicks:
                return {
                    "texts": ["服务器维护中，预计11点开启！", "进入游戏"],
                    "boxes": [
                        [[270, 180], [690, 180], [690, 220], [270, 220]],
                        [[420, 590], [540, 590], [540, 630], [420, 630]],
                    ],
                    "scores": [0.99, 0.99],
                    "latency_ms": 1,
                }
            elif (getattr(state, "restart_frames", 0) > state.clicks
                  or state.now < getattr(state, "restart_visible_until", 0)):
                return {
                    "texts": ["需要重启应用", getattr(state, "restart_button", "重启"), "进入游戏"],
                    "boxes": [
                        [[370, 180], [590, 180], [590, 220], [370, 220]],
                        [[440, 370], [520, 370], [520, 400], [440, 400]],
                        [[420, 590], [540, 590], [540, 630], [420, 630]],
                    ],
                    "scores": [0.99, 0.99, 0.99],
                    "latency_ms": 1,
                }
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
                title_visible = (
                    state.title and state.now >= state.title_visible_at
                    and not (state.hide_title_on_click and state.clicks)
                )
                if title_visible:
                    state.now += state.title_ocr_delay
                texts = ["进入游戏"] if title_visible else []
            return {
                "texts": texts,
                "boxes": [[[250, 110], [390, 110], [390, 140], [250, 140]]],
                "scores": [0.99],
                "latency_ms": 1,
            }

    monkeypatch.setattr(tasks, "time", Clock)
    monkeypatch.setattr(tasks.asyncio, "sleep", sleep)
    monkeypatch.setattr(browser_tasks, "Vision", FakeVision)
    monkeypatch.setattr(tasks.CloudSite, "require_identity", identity)
    monkeypatch.setattr(tasks.CloudSite, "video_status", video_status)
    from cloud_nte.game.common.visual import VisualGame

    monkeypatch.setattr(VisualGame, "dismiss_reward", AsyncMock(return_value=False))
    page = SimpleNamespace(
        mouse=SimpleNamespace(move=AsyncMock(), click=AsyncMock(side_effect=click)),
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
        frames=SimpleNamespace(capture=AsyncMock(return_value=b"frame"), last_latency_ms=1),
    )
    return state, tasks.TaskContext(browser, "12345", Mock(), Mock())


async def test_title_click_retries_when_first_click_did_not_enter(navigation):
    state, ctx = navigation
    await tasks.enter_world(ctx)
    assert state.clicks == 2
    assert state.now >= 3
    assert any("进入游戏完成" in call.args[0] for call in ctx.log.call_args_list)


async def test_read_only_entry_stops_at_login_reward_without_collecting(navigation, monkeypatch):
    from cloud_nte.game.common.visual import TextHit, VisualGame

    state, ctx = navigation
    reward = TextHit("点击领取今日奖励", .99, .5, .9, .18, .04)
    monkeypatch.setattr(VisualGame, "texts", AsyncMock(return_value=[reward]))
    with pytest.raises(TaskError, match="只读进场") as error:
        await tasks.enter_world(ctx, read_only_entry=True)
    assert error.value.code == "readonly_reward" and not state.clicks
    VisualGame.dismiss_reward.assert_not_awaited()


async def test_title_skips_health_and_login_overlays_before_click(navigation):
    state, ctx = navigation
    state.ready_after = 1
    await tasks.enter_world(ctx)
    assert state.ocr_before_click == [(1280, 0, 640, 180), (480, 324, 960, 702)]


async def test_late_title_click_leaves_time_to_confirm_a_new_map_frame(navigation):
    state, ctx = navigation
    state.title_visible_at = ctx.title_timeout_seconds - 2
    state.title_ocr_delay = 10
    state.hide_title_on_click = True
    state.loading = True
    state.ready_after, state.map_ready_at = 1, ctx.title_timeout_seconds + 90
    await tasks.enter_world(ctx)
    assert ctx.title_timeout_seconds < state.first_click_at < state.map_ready_at
    assert state.clicks == 1
    assert state.now >= state.map_ready_at
    assert any("加载画面（0%）" in call.args[0] for call in ctx.log.call_args_list)


async def test_late_title_read_after_grace_window_does_not_click(navigation):
    state, ctx = navigation
    state.title_visible_at = ctx.title_timeout_seconds - 2
    state.title_ocr_delay = 35
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert raised.value.code == "title_not_found"
    assert state.clicks == 0


async def test_loading_progress_does_not_extend_the_configured_world_deadline(navigation):
    state, ctx = navigation
    state.loading = True
    state.ready_after = 100
    ctx.world_load_timeout_seconds = 40
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert state.clicks == 1
    assert raised.value.code == "world_load_timeout"
    assert raised.value.details["loading_percent"] == 0
    assert 40 <= raised.value.details["map_wait_seconds"] < 43


@pytest.mark.parametrize(("profile", "explicit", "budget"), [("balanced", None, 20), ("low_cpu", None, 35), ("low_cpu", 8, 8)])
async def test_low_cpu_extends_only_default_text_wait(navigation, monkeypatch, profile, explicit, budget):
    from cloud_nte.game.common import visual

    state, ctx = navigation
    ctx.ocr_profile = profile
    monkeypatch.setattr(visual, "time", tasks.time)
    game = visual.VisualGame(ctx)
    game.find = AsyncMock(return_value=None)
    kwargs = {} if explicit is None else {"timeout": explicit}
    with pytest.raises(TaskError) as raised:
        await game.wait_text("探索指南", **kwargs)
    assert raised.value.details["timeout_seconds"] == budget
    assert raised.value.details["ocr_misses"] == game.find.await_count
    assert budget <= state.now <= budget + .6


async def test_known_cloud_update_dialog_retries_then_enters(navigation):
    state, ctx = navigation
    state.update_failures = 1
    await tasks.enter_world(ctx)
    assert state.clicks == 2
    assert any("更新失败，已重试" in call.args[0] for call in ctx.log.call_args_list)


@pytest.mark.parametrize("clicks", [0, 1])
async def test_maintenance_notice_takes_priority_over_visible_title(navigation, clicks):
    state, ctx = navigation
    state.maintenance_after = clicks
    with pytest.raises(TaskError) as error:
        await tasks.enter_world(ctx)
    assert error.value.code == "server_maintenance"
    assert "预计11点开启" in error.value.message
    assert state.clicks == clicks


async def test_cloud_update_retries_are_bounded(navigation):
    state, ctx = navigation
    state.update_failures, state.ready_after = 100, 100
    with pytest.raises(TaskError) as error:
        await tasks.enter_world(ctx)
    assert error.value.code == "cloud_update_failed"
    assert state.clicks == 2


@pytest.mark.parametrize("restarts", [1, 2])
async def test_completed_update_rechecks_restart_prompt_then_title(navigation, restarts):
    state, ctx = navigation
    state.restart_frames = restarts
    state.ready_after = restarts + 1
    await tasks.enter_world(ctx)
    assert state.clicks == restarts + 1
    for click in ctx.browser.page.mouse.click.await_args_list[:restarts]:
        assert click.args[:2] == pytest.approx((960, 709))
        assert click.kwargs["delay"] == 160
    assert sum("重启应用" in call.args[0] for call in ctx.log.call_args_list) == restarts


async def test_update_does_not_click_a_frozen_pre_restart_frame(navigation):
    state, ctx = navigation
    state.restart_visible_until = 14
    await tasks.enter_world(ctx)
    assert state.clicks == 2
    assert [call.kwargs["delay"] for call in ctx.browser.page.mouse.click.await_args_list] == [160, 140]


async def test_maintenance_after_restart_stops_before_second_input(navigation):
    state, ctx = navigation
    state.restart_frames, state.maintenance_after = 2, 1
    with pytest.raises(TaskError) as error:
        await tasks.enter_world(ctx)
    assert error.value.code == "server_maintenance"
    assert state.clicks == 1


@pytest.mark.parametrize("button, clicks, code", [
    ("重启", 2, "cloud_restart_failed"), ("确认", 0, "title_not_found"),
])
async def test_stuck_or_unclear_restart_never_clicks_background(navigation, button, clicks, code):
    state, ctx = navigation
    state.restart_frames, state.restart_button, state.ready_after = 3, button, 4
    with pytest.raises(TaskError) as error:
        await tasks.enter_world(ctx)
    assert error.value.code == code
    assert state.clicks == clicks


async def test_title_click_is_bounded_and_never_reports_unconfirmed_map(navigation):
    state, ctx = navigation
    state.ready_after = 100
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert raised.value.code == "world_load_timeout"
    assert "新画面仍显示标题按钮" in raised.value.message
    assert raised.value.details["title_click_attempts"] == 3
    assert state.clicks == 3


async def test_already_in_map_does_not_click_title_coordinates(navigation):
    state, ctx = navigation
    state.ready_after = 0
    await tasks.enter_world(ctx)
    assert state.clicks == 0


async def test_verification_interrupts_title_navigation(navigation):
    state, ctx = navigation
    state.challenge = True
    with pytest.raises(TaskError) as raised:
        await tasks.enter_world(ctx)
    assert raised.value.status == "waiting_login"
    assert state.clicks == 0


async def test_login_permit_is_handled_before_waiting_for_first_hud(navigation, monkeypatch):
    from cloud_nte.game.common.visual import VisualGame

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
    from cloud_nte.game.common.visual import VisualGame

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
    assert state.now <= ctx.title_timeout_seconds + 37


def test_detect_non_16_9_frame_flags_4_3_and_pillarboxed_frames():
    import numpy as np

    normal = np.full((1080, 1920, 3), 80, dtype=np.uint8)
    assert tasks.detect_non_16_9_frame(normal) is None

    four_by_three = np.full((960, 1280, 3), 80, dtype=np.uint8)
    issue = tasks.detect_non_16_9_frame(four_by_three)
    assert issue is not None and "1280×960" in issue

    pillarboxed = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pillarboxed[:, 240:1680] = 90
    issue = tasks.detect_non_16_9_frame(pillarboxed)
    assert issue is not None and "左右黑边" in issue

    dark_loading = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert tasks.detect_non_16_9_frame(dark_loading) is None


async def test_recover_widescreen_viewport_nudges_and_confirms_16_9(monkeypatch):
    monkeypatch.setattr(tasks.asyncio, "sleep", AsyncMock())
    set_sizes = []
    dispatched = []

    async def set_viewport(size):
        set_sizes.append(size)

    async def evaluate(expr):
        dispatched.append(expr)
        return None

    logs = []
    ctx = SimpleNamespace(
        browser=SimpleNamespace(
            page=SimpleNamespace(set_viewport_size=set_viewport, evaluate=evaluate),
            frames=SimpleNamespace(viewport={"width": 1920, "height": 1080}),
        ),
        log=logs.append,
    )
    site = SimpleNamespace(
        video_status=AsyncMock(
            side_effect=[{"width": 800, "height": 600}, {"width": 1920, "height": 1080}]
        )
    )
    assert await tasks._recover_widescreen_viewport(ctx, site, "非 16:9 画面比例（800×600）") is True
    assert set_sizes == [{"width": 1918, "height": 1080}, {"width": 1920, "height": 1080}]
    assert len(dispatched) == 1
    assert any("已同步为 16:9（1920×1080）" in msg for msg in logs)
