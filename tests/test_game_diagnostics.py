import asyncio
import queue
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
from playwright.async_api import Error as PlaywrightError

from cloud_nte.game import runner
from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import GameFrame, VisualGame
from cloud_nte.orchestration import tasks
from cloud_nte.planning.plans import ModuleInstance, PlanInput
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import (
    BrowserDisconnected,
    BrowserPageCrashed,
    BrowserSession,
    CloudSite,
    FrameSource,
    InputController,
    TaskError,
)


async def test_lost_video_keeps_last_verified_game_frame_and_failure_stage(monkeypatch, tmp_path):
    site = SimpleNamespace(
        open=AsyncMock(),
        require_identity=AsyncMock(),
        ready_balance=AsyncMock(return_value={"free_minutes": 30}),
        enter_game=AsyncMock(),
        exit_game=AsyncMock(),
    )
    monkeypatch.setattr(runner, "CloudSite", lambda browser: site)

    async def lost_video(ctx):
        ctx._last_game_frame = b"previous verified game frame"
        raise TaskError("no_video", "video disappeared")

    monkeypatch.setattr(tasks, "enter_world", lost_video)
    browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    ctx = tasks.TaskContext(
        browser,
        "12345",
        lambda message: None,
        lambda event: None,
        artifact_dir=tmp_path,
        run_id="fixture",
    )
    operation = AsyncMock()
    result = await runner.run_game(ctx, runner.RoutineParams(timeout_seconds=120), operation)
    assert result["code"] == "no_video" and result["details"]["stage"] == "enter_world"
    assert (tmp_path / result["evidence"]["last_game_frame"]).read_bytes() == ctx._last_game_frame
    operation.assert_not_awaited()
    browser.input.release.assert_awaited_once()
    site.exit_game.assert_awaited_once()


@pytest.mark.parametrize("map_ready", [True, False])
async def test_plan_with_unclear_resource_tabs_only_starts_after_returning_to_world(monkeypatch, map_ready):
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(), enter_game=AsyncMock(),
                           ready_balance=AsyncMock(return_value={"free_minutes": 30}), exit_game=AsyncMock())
    monkeypatch.setattr(runner, "CloudSite", lambda _: site)
    monkeypatch.setattr(tasks, "enter_world", AsyncMock())
    browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    ctx = tasks.TaskContext(browser, "12345", lambda _: None, lambda _: None)
    game = SimpleNamespace(guide=AsyncMock(side_effect=TaskError("game_page_not_recognized", "标签不清")),
                           ensure_map=AsyncMock(side_effect=None if map_ready else TaskError("map_not_ready", "未返回")),
                           capture_evidence=AsyncMock(), evidence={}, step_results=[])
    monkeypatch.setattr(runner, "VisualGame", lambda _: game)
    operation = AsyncMock(return_value={"status": "succeeded"})
    result = await runner.run_game(ctx, runner.RoutineParams(timeout_seconds=120), operation, sample_stamina=True)
    game.ensure_map.assert_awaited_once()
    if map_ready:
        assert result["status"] == "succeeded"
        operation.assert_awaited_once()
    else:
        assert result["code"] == "map_not_ready"
        operation.assert_not_awaited()


@pytest.mark.parametrize(("kind", "samples"), [("overworld_v2", False), ("stamina", True)])
async def test_plan_samples_stamina_only_if_a_selected_module_uses_it(monkeypatch, kind, samples):
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(), enter_game=AsyncMock(),
                           ready_balance=AsyncMock(return_value={"free_minutes": 30}), exit_game=AsyncMock())
    monkeypatch.setattr(runner, "CloudSite", lambda _: site)
    monkeypatch.setattr(tasks, "enter_world", AsyncMock(return_value=None))
    sample = AsyncMock()
    monkeypatch.setattr(navigation, "read_stamina", sample)
    game = SimpleNamespace(guide=AsyncMock(), ensure_map=AsyncMock(), evidence={})
    monkeypatch.setattr(runner, "VisualGame", lambda _: game)
    execute = AsyncMock(return_value={"status": "succeeded", "steps": []})
    monkeypatch.setattr(runner, "execute_steps", execute)
    browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    ctx = tasks.TaskContext(browser, "12345", lambda _: None, lambda _: None)
    ctx.plan_config = PlanInput(name="测试", modules=[ModuleInstance(kind=kind)]).model_dump()

    result = await runner.daily_task(ctx, runner.RoutineParams())

    assert result["status"] == "succeeded"
    assert game.guide.await_count == sample.await_count == game.ensure_map.await_count == int(samples)
    execute.assert_awaited_once()


async def test_browser_error_after_stamina_sample_reports_phase_without_raw_error(monkeypatch, tmp_path):
    site = SimpleNamespace(open=AsyncMock(), require_identity=AsyncMock(), enter_game=AsyncMock(),
                           ready_balance=AsyncMock(return_value={"free_minutes": 30}), exit_game=AsyncMock())
    monkeypatch.setattr(runner, "CloudSite", lambda _: site)
    monkeypatch.setattr(tasks, "enter_world", AsyncMock(return_value=None))
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(57, 360)))
    release = AsyncMock()
    browser = SimpleNamespace(input=SimpleNamespace(release=release))
    ctx = tasks.TaskContext(browser, "12345", lambda _: None, lambda _: None,
                            artifact_dir=tmp_path, run_id="guide")
    ctx._last_game_frame = b"guide frame"

    async def capture(*args, **kwargs):
        release.assert_awaited_once()

    game = SimpleNamespace(
        guide=AsyncMock(), evidence={}, step_results=[], ctx=ctx, browser=browser,
        capture_evidence=AsyncMock(side_effect=capture),
        ensure_map=AsyncMock(side_effect=PlaywrightError(
            "Page.evaluate: Execution context was destroyed at https://example.invalid/private-data"
        )),
    )
    monkeypatch.setattr(runner, "VisualGame", lambda _: game)
    operation = AsyncMock()

    result = await runner.run_game(ctx, runner.RoutineParams(), operation, sample_stamina=True)

    assert result["code"] == "browser_command_failed"
    assert result["details"] == {"stage": "execute_task", "execution_phase": "return_from_stamina_screen",
                                 "browser_operation": "Page.evaluate", "browser_failure": "frame_context_changed",
                                 "screenshot_source": "last_verified_frame"}
    assert "private-data" not in repr(result)
    operation.assert_not_awaited()


@pytest.mark.parametrize("held", [False, True])
async def test_game_capture_retries_transient_error_only_without_held_keys(held):
    video = SimpleNamespace(count=AsyncMock(return_value=1), bounding_box=AsyncMock(
        return_value={"x": 40, "y": 0, "width": 80, "height": 60},
    ))
    error = PlaywrightError("Page.screenshot: Protocol error: Unable to capture screenshot")
    page = SimpleNamespace(locator=Mock(return_value=SimpleNamespace(first=video)),
                           viewport_size={"width": 160, "height": 100},
                           screenshot=AsyncMock(side_effect=[error, b"new game frame"]))
    frames = FrameSource(page, input_controller=SimpleNamespace(held={"w"} if held else set()))
    if held:
        with pytest.raises(TaskError) as raised:
            await frames.capture(game_only=True)
        assert raised.value.code == "game_frame_capture_failed"
        assert raised.value.details["capture_attempts"] == 1
        page.screenshot.assert_awaited_once()
    else:
        assert await frames.capture(game_only=True) == b"new game frame"
        assert frames.game_capture_retries == 1 and video.bounding_box.await_count == 2


async def test_single_sample_capture_does_not_stack_transient_retries():
    video = SimpleNamespace(count=AsyncMock(return_value=1), bounding_box=AsyncMock(
        return_value={"x": 40, "y": 0, "width": 80, "height": 60},
    ))
    page = SimpleNamespace(
        locator=Mock(return_value=SimpleNamespace(first=video)),
        viewport_size={"width": 160, "height": 100},
        screenshot=AsyncMock(side_effect=PlaywrightError(
            "Page.screenshot: Protocol error: Unable to capture screenshot"
        )),
    )
    frames = FrameSource(page, input_controller=SimpleNamespace(held=set()))
    with pytest.raises(TaskError) as raised:
        await frames.capture(game_only=True, max_game_capture_attempts=1)
    assert raised.value.details["capture_attempts"] == 1
    assert frames.game_capture_retries == 0
    page.screenshot.assert_awaited_once()


async def test_visual_frame_reuses_a_recent_capture_as_stale_and_blocks_movement():
    pixels = np.zeros((20, 30, 3), dtype="uint8")
    browser = SimpleNamespace(
        input=SimpleNamespace(held=set(), release=AsyncMock()),
        frames=SimpleNamespace(
            capture=AsyncMock(side_effect=TaskError(
                "game_frame_capture_failed", "capture failed",
                details={"browser_failure": "timeout"}
            )),
            last_game_video_frames=None,
        ),
    )
    ctx = SimpleNamespace(
        emit=Mock(), _last_game_frame=b"trusted", ocr_profile="low_cpu",
    )
    game = object.__new__(VisualGame)
    game.ctx, game.browser = ctx, browser
    game.vision = SimpleNamespace(decode=Mock())
    game.current = GameFrame(pixels, b"trusted", 30, 20, time.monotonic() - .2)
    game.checkpoint = AsyncMock()

    stale = await game.frame(fresh=True)

    assert stale.stale and stale.data == b"trusted"
    assert browser.stale_game_frame is True
    browser.input.release.assert_not_awaited()
    browser.frames.capture.assert_awaited_once_with(game_only=True)
    page = SimpleNamespace(keyboard=SimpleNamespace(down=AsyncMock()))
    controller = InputController(page, browser=browser)
    with pytest.raises(TaskError, match="尚未刷新"):
        await controller.key_down("w")
    page.keyboard.down.assert_not_awaited()


@pytest.mark.parametrize("reason,held,profile,retry", [
    ("timeout", False, "low_cpu", True),
    ("screenshot_unavailable", False, "low_cpu", True),
    ("frame_context_changed", False, "low_cpu", True),
    ("command_error", False, "low_cpu", False),
    ("timeout", True, "low_cpu", False),
    ("timeout", False, "balanced", False),
])
async def test_first_game_frame_retries_only_transient_reads_without_held_keys(reason, held, profile, retry):
    failure = TaskError("game_frame_capture_failed", "capture failed", details={"browser_failure": reason})
    frames = SimpleNamespace(capture=AsyncMock(side_effect=[failure, b"fresh"]), game_capture_retries=0)
    game = object.__new__(VisualGame)
    game.browser = SimpleNamespace(input=SimpleNamespace(held={"w"} if held else set()), frames=frames)
    game.ctx = SimpleNamespace(ocr_profile=profile)
    game.vision = SimpleNamespace(decode=Mock(return_value=np.zeros((20, 30, 3), dtype="uint8")))
    game.current = game.last_video = None
    game.checkpoint = AsyncMock()
    game.tap = AsyncMock()
    if retry:
        assert (await game.frame()).data == b"fresh"
    else:
        with pytest.raises(TaskError, match="capture failed"):
            await game.frame()
    assert frames.capture.await_count == game.checkpoint.await_count == 1 + int(retry)
    assert frames.game_capture_retries == int(retry)
    game.tap.assert_not_awaited()


async def test_first_game_frame_retry_stops_on_repeat_error_or_account_loss():
    failure = TaskError("game_frame_capture_failed", "capture failed", details={"browser_failure": "timeout"})
    for lost in (True, False):
        frames = SimpleNamespace(capture=AsyncMock(side_effect=failure))
        game = object.__new__(VisualGame)
        game.ctx = SimpleNamespace(ocr_profile="low_cpu")
        game.browser = SimpleNamespace(input=SimpleNamespace(held=set()), frames=frames)
        game.current = None
        game.checkpoint = AsyncMock(side_effect=[None, TaskError("account_in_use", "occupied") if lost else None])
        with pytest.raises(TaskError) as caught:
            await game.frame()
        assert caught.value.code == ("account_in_use" if lost else "game_frame_capture_failed")
        assert frames.capture.await_count == (1 if lost else 2)


async def test_visual_frame_does_not_reuse_an_old_capture_as_stale():
    pixels = np.zeros((20, 30, 3), dtype="uint8")
    browser = SimpleNamespace(
        input=SimpleNamespace(held=set()),
        frames=SimpleNamespace(
            capture=AsyncMock(side_effect=TaskError(
                "game_frame_capture_failed", "capture failed",
                details={"browser_failure": "timeout"}
            )),
        ),
    )
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(emit=Mock(), _last_game_frame=b"trusted")
    game.browser = browser
    game.vision = SimpleNamespace(decode=Mock())
    game.current = GameFrame(pixels, b"trusted", 30, 20, time.monotonic() - 10)
    game.checkpoint = AsyncMock()

    with pytest.raises(TaskError, match="capture failed"):
        await game.frame(fresh=True)


async def test_capture_layout_then_timeout_retries_without_input(monkeypatch):
    bounds = {"x": 40, "y": 0, "width": 80, "height": 60}
    video = SimpleNamespace(count=AsyncMock(return_value=1),
                            bounding_box=AsyncMock(side_effect=[None, bounds, bounds, bounds]))
    page = SimpleNamespace(locator=Mock(return_value=SimpleNamespace(first=video)),
                           viewport_size={"width": 160, "height": 100},
                           screenshot=AsyncMock(side_effect=[TimeoutError(), TimeoutError(), b"frame"]))
    frames = FrameSource(page, input_controller=SimpleNamespace(held=set()))
    pause = AsyncMock()
    monkeypatch.setattr("cloud_nte.runtime.browser.asyncio.sleep", pause)
    assert await frames.capture(game_only=True) == b"frame"
    assert [c.args[0] for c in pause.await_args_list] == [0.3, 0.8, 1.5]
    assert page.screenshot.await_args.kwargs["timeout"] == 8000


async def test_step_failure_captures_required_screenshot_even_when_diagnostics_disabled(
    monkeypatch, tmp_path
):
    tmp_path = tmp_path / "中文名" / "AppData" / "Local" / "CloudNTE" / "data" / "artifacts"
    tmp_path.mkdir(parents=True)
    emitted = []
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(
        run_id="run1",
        artifact_dir=tmp_path,
        diagnostics={"screenshots": False},
        emit=emitted.append,
        _last_game_frame=None,
    )
    game.evidence = {}
    game.current = None
    game.frame = AsyncMock(return_value=SimpleNamespace(data=b"live-error-png"))
    game.browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    game.ensure_map = AsyncMock()

    monkeypatch.setattr(
        runner, "courier", AsyncMock(side_effect=TaskError("panel_unknown", "未识别到订单页"))
    )
    result = await runner.execute_steps(game, RoutineConfig(), ["courier"])
    shot = result["steps"][0]["details"]["screenshot"]
    assert shot == "run1_courier_failed.png"
    assert (tmp_path / shot).read_bytes() == b"live-error-png"
    assert game.evidence["courier_failed"] == shot
    step_events = [e for e in emitted if e.get("type") == "step_result"]
    assert step_events[-1]["details"]["details"]["screenshot"] == shot


async def test_step_failure_falls_back_to_cached_frame_when_live_capture_fails(
    monkeypatch, tmp_path
):
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(
        run_id="run2",
        artifact_dir=tmp_path,
        diagnostics={"screenshots": False},
        emit=lambda event: None,
        _last_game_frame=b"cached-frame-png",
    )
    game.evidence = {}
    game.current = None
    game.frame = AsyncMock(side_effect=TaskError("no_video", "画面中断"))
    game.browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    game.ensure_map = AsyncMock()

    monkeypatch.setattr(
        runner, "courier", AsyncMock(side_effect=TaskError("panel_unknown", "未识别到订单页"))
    )
    result = await runner.execute_steps(game, RoutineConfig(), ["courier"])
    shot = result["steps"][0]["details"]["screenshot"]
    assert shot == "run2_courier_failed.png"
    assert (tmp_path / shot).read_bytes() == b"cached-frame-png"
    assert game.evidence["courier_failed"] == shot


async def test_waiting_login_step_error_does_not_capture_screenshot(monkeypatch, tmp_path):
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            run_id="run3",
            artifact_dir=tmp_path,
            diagnostics={"screenshots": True},
            emit=lambda event: None,
            _last_game_frame=b"should-not-write",
        ),
        evidence={},
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(
        runner,
        "courier",
        AsyncMock(side_effect=TaskError("login_expired", "登录已过期", "waiting_login")),
    )
    with pytest.raises(TaskError) as exc:
        await runner.execute_steps(game, RoutineConfig(), ["courier"])
    assert exc.value.status == "waiting_login"
    game.capture_evidence.assert_not_awaited()
    assert list(tmp_path.glob("*.png")) == []


async def test_zero_star_partial_patrol_continues_to_gifts_and_activity(monkeypatch):
    from cloud_nte.game.common.results import StepResult, complete
    from cloud_nte.game.common.visual import TextHit
    from cloud_nte.game.modules.daily import adventures
    from cloud_nte.game.modules.gifts import gifts
    from cloud_nte.planning.routine import GiftTarget

    events = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=events.append, ocr_profile="low_cpu"),
        phone=AsyncMock(), find=AsyncMock(return_value=None), wait_text=AsyncMock(),
        tap=AsyncMock(), click_text=AsyncMock(), capture_evidence=AsyncMock(),
        texts=AsyncMock(return_value=[TextHit(t, .93, x, .77, .03, .02)
                                     for t, x in [("集市", .75), ("霸遇", .811), ("编队", .88)]]),
    )
    partial = StepResult("partial", "已消星返场", details=dict(
        stop_reason="time_limit", world_verified=True, wanted_stars=0))
    monkeypatch.setattr(adventures, "run_adventure", AsyncMock(return_value=partial))
    monkeypatch.setattr(gifts, "select_character", AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=5))
    monkeypatch.setattr(gifts, "reset_inventory", AsyncMock())
    selection = (1, dict(daily=1, character=3, special=False), 9)
    monkeypatch.setattr(gifts, "select_liked_normal", AsyncMock(return_value=selection))
    send = AsyncMock(return_value=dict(count=1, daily_after=0, character_after=2))
    monkeypatch.setattr(gifts, "give_once", send)
    activity = AsyncMock(return_value=complete("活跃度已确认"))
    monkeypatch.setattr(runner.daily, "activity_rewards", activity)
    config = RoutineConfig(gifts=[GiftTarget(character="甲")], continue_on_step_failure=False)
    steps = ["overworld_v2", "gifts", "activity_rewards"]
    outcome = await runner.execute_steps(game, config, steps)
    assert outcome["status"] == "partial"
    assert [step["step"] for step in outcome["steps"]] == steps
    assert [s["status"] for s in outcome["steps"]] == ["partial", "succeeded", "succeeded"]
    game.tap.assert_awaited_once_with(.811, .77, settle=1.5)
    send.assert_awaited_once()
    activity.assert_awaited_once()


async def test_failed_gift_records_unstarted_activity_without_claiming(monkeypatch):
    events = []
    game = SimpleNamespace(ctx=SimpleNamespace(emit=events.append), capture_evidence=AsyncMock(return_value=None))
    monkeypatch.setattr(runner, "gifts", AsyncMock(side_effect=TaskError("gift_debit_unconfirmed", "扣次未确认")))
    activity = AsyncMock()
    monkeypatch.setattr(runner.daily, "activity_rewards", activity)
    modules = [ModuleInstance(kind="gifts"), ModuleInstance(kind="activity_rewards")]
    outcome = await runner.execute_steps(
        game, RoutineConfig(continue_on_step_failure=False),
        ["gifts", "activity_rewards"], modules=modules, step_offset=1,
    )
    assert outcome["status"] == "failed"
    failed, pending = outcome["steps"]
    assert failed["code"] == "gift_debit_unconfirmed"
    assert pending["module_id"] == modules[1].id and pending["index"] == pending["total"] == 3
    assert pending["status"] == "skipped" and not pending["verified"]
    assert pending["code"] == "previous_step_failed" and pending["details"]["blocked_by"] == "gifts"
    assert [e["details"] for e in events if e["type"] == "step_result"] == [failed, pending]
    activity.assert_not_awaited()


def test_low_cpu_raster_limit_is_only_for_headless_linux():
    from cloud_nte.runtime.browser import chromium_launch_args

    flag = "--num-raster-threads=1"
    assert flag in chromium_launch_args(headless=True, platform_name="linux", low_cpu=True)
    assert flag not in chromium_launch_args(headless=True, platform_name="linux")
    assert flag not in chromium_launch_args(headless=False, platform_name="linux", low_cpu=True)
    assert flag not in chromium_launch_args(headless=True, platform_name="darwin", low_cpu=True)


async def test_crashed_page_keeps_cached_evidence_and_stops_the_plan(monkeypatch, tmp_path):
    browser = SimpleNamespace(page=None, input=SimpleNamespace(page_crashed=True))
    game = SimpleNamespace(
        browser=browser, capture_evidence=AsyncMock(), evidence={},
        ctx=SimpleNamespace(run_id="crashed", artifact_dir=tmp_path, emit=lambda _: None,
                            _last_game_frame=b"last game frame"),
    )
    monkeypatch.setattr(runner, "courier", AsyncMock(side_effect=BrowserPageCrashed()))
    with pytest.raises(BrowserPageCrashed):
        await runner.execute_steps(game, RoutineConfig(continue_on_step_failure=True), ["courier", "mail"])
    assert len(game.step_results) == 1
    assert (tmp_path / game.step_results[0]["details"]["screenshot"]).read_bytes() == b"last game frame"
    game.capture_evidence.assert_not_awaited()
    await CloudSite(browser).exit_game()


@pytest.mark.parametrize("error", [
    Exception("Connection closed while reading from the driver"),
    pytest.param(PlaywrightError(
        "Page.evaluate: Target page, context or browser has been closed"), id="closed-target"),
])
async def test_driver_exit_keeps_the_failed_step_and_cached_frame(monkeypatch, tmp_path, error):
    browser = SimpleNamespace(page=None, input=InputController(None))
    game = SimpleNamespace(browser=browser, capture_evidence=AsyncMock(), evidence={},
                           ctx=SimpleNamespace(run_id="lost", artifact_dir=tmp_path, emit=lambda _: None,
                                               _last_game_frame=b"confirmed game frame"))
    monkeypatch.setattr(runner, "courier", AsyncMock(side_effect=error))
    with pytest.raises(BrowserDisconnected):
        await runner.execute_steps(game, RoutineConfig(continue_on_step_failure=True), ["courier", "mail"])
    failed, = game.step_results
    assert failed["code"] == "browser_disconnected" and browser.input.disconnected
    assert (tmp_path / failed["details"]["screenshot"]).read_bytes() == b"confirmed game frame"
    game.capture_evidence.assert_not_awaited()
    await CloudSite(browser).exit_game()


async def test_closed_driver_during_teardown_still_releases_the_profile(tmp_path):
    session = BrowserSession(tmp_path/"chrome", tmp_path/"profile")
    session.profile.mkdir(parents=True, exist_ok=True)
    session.lock.acquire(timeout=1)
    session.context = SimpleNamespace(close=AsyncMock(side_effect=PlaywrightError("Target page, context or browser has been closed")))
    session.playwright = SimpleNamespace(stop=AsyncMock(side_effect=Exception("Connection closed while reading from the driver")))
    await session.__aexit__(None, None, None)
    assert not session.lock.is_locked


def test_weekly_reward_and_controller_json_safe_handle_numpy_float32(monkeypatch):
    import json

    import numpy as np

    from cloud_nte.game.modules.stamina import weekly_reward
    from cloud_nte.orchestration.controller import _json_safe

    preds = np.zeros((5, 1), dtype=np.float32)
    preds[0, 0] = np.float32(320.0)
    preds[1, 0] = np.float32(240.0)
    preds[2, 0] = np.float32(40.0)
    preds[3, 0] = np.float32(60.0)
    preds[4, 0] = np.float32(0.85)

    class FakeModel:
        def __init__(self, out):
            self._out = out

        def input(self):
            return SimpleNamespace(shape=(1, 3, 640, 640))

        def output(self):
            return "out"

        def __call__(self, blob):
            return {"out": [self._out]}

    monkeypatch.setattr(weekly_reward, "detector", lambda: FakeModel(preds))
    frame = SimpleNamespace(
        width=1920,
        height=1080,
        pixels=np.zeros((1080, 1920, 3), dtype=np.uint8),
    )
    hit = weekly_reward._candidate(frame, full_view=True)
    assert hit is not None
    assert all(type(getattr(hit, attr)) is float for attr in ("score", "x", "y", "width", "height"))

    payload = _json_safe({"waypoints": [{"x": np.float32(0.512), "y": np.float32(0.384)}]})
    assert type(payload["waypoints"][0]["x"]) is float
    json.dumps(payload)


@pytest.mark.parametrize("name", ["renderD128", "card0"])
def test_linux_gpu_requires_read_write_access(tmp_path, monkeypatch, name):
    import os

    from cloud_nte.runtime.browser import linux_has_gpu_device

    monkeypatch.setattr("sys.platform", "linux")
    assert not linux_has_gpu_device(tmp_path / "missing")
    (tmp_path / "controlD64").touch()
    assert not linux_has_gpu_device(tmp_path)
    device = tmp_path / name
    device.touch()
    assert linux_has_gpu_device(tmp_path)
    access = Mock(return_value=False)
    monkeypatch.setattr(os, "access", access)
    assert not linux_has_gpu_device(tmp_path)
    access.assert_called_once_with(device, os.R_OK | os.W_OK)


def test_chromium_launch_args_for_desktop_and_linux_containers():
    from cloud_nte.runtime.browser import (
        LINUX_MIN_SHM_BYTES,
        chromium_launch_args,
        game_session_failure,
    )

    for platform_name in ("win32", "darwin"):
        args = chromium_launch_args(
            headless=True,
            platform_name=platform_name,
            shm_bytes=512 * 1024 * 1024,
            has_gpu=False,
            window_args=["--window-size=1280,720"],
        )
        assert "--disable-dev-shm-usage" not in args
        assert "--disable-gpu" not in args
        assert "--mute-audio" in args
        assert "--window-size=1280,720" in args

    linux_low_shm = chromium_launch_args(
        headless=True,
        platform_name="linux",
        shm_bytes=1024 * 1024 * 1024,
        has_gpu=False,
    )
    assert "--disable-dev-shm-usage" in linux_low_shm
    assert "--disable-gpu" in linux_low_shm

    linux_large_shm_no_gpu = chromium_launch_args(
        headless=True,
        platform_name="linux",
        shm_bytes=LINUX_MIN_SHM_BYTES,
        has_gpu=False,
    )
    assert "--disable-dev-shm-usage" not in linux_large_shm_no_gpu
    assert "--disable-gpu" in linux_large_shm_no_gpu

    linux_with_gpu = chromium_launch_args(
        headless=True,
        platform_name="linux",
        shm_bytes=2 * 1024 * 1024 * 1024,
        has_gpu=True,
    )
    assert "--disable-dev-shm-usage" not in linux_with_gpu
    assert "--disable-gpu" not in linux_with_gpu
    gpu_args = {
        "--enable-gpu",
        "--ignore-gpu-blocklist",
        "--enable-features=AcceleratedVideoDecoder,AcceleratedVideoDecodeLinuxGL",
    }
    assert gpu_args.issubset(linux_with_gpu)
    assert sum(arg.startswith("--enable-features=") for arg in linux_with_gpu) == 1
    assert sum(arg.startswith("--disable-features=") for arg in linux_with_gpu) == 1
    assert gpu_args.isdisjoint(linux_large_shm_no_gpu)
    assert gpu_args.isdisjoint(chromium_launch_args(headless=False, platform_name="linux", has_gpu=True))
    assert gpu_args.isdisjoint(chromium_launch_args(headless=True, platform_name="darwin", has_gpu=True))

    linux_headed_no_gpu = chromium_launch_args(
        headless=False,
        platform_name="linux",
        shm_bytes=2 * 1024 * 1024 * 1024,
        has_gpu=False,
    )
    assert "--disable-gpu" not in linux_headed_no_gpu
    assert "--mute-audio" not in linux_headed_no_gpu

    fake_browser = SimpleNamespace(
        input=InputController(None),
        launch_args=["--disable-dev-shm-usage", "--disable-gpu"],
    )
    fake_browser.input.browser = fake_browser
    crashed = game_session_failure(fake_browser, PlaywrightError("Page.screenshot: Target crashed"))
    assert isinstance(crashed, BrowserPageCrashed)
    assert crashed.details["disable_dev_shm_usage"] is True
    assert crashed.details["disable_gpu"] is True
    assert "mem_available_mb" in crashed.details


async def test_fast_video_canvas_capture_and_png_normalization():
    import base64

    import cv2
    import numpy as np

    from cloud_nte.runtime.browser import FrameSource, ensure_png_bytes

    img = np.full((36, 64, 3), (40, 120, 200), dtype=np.uint8)
    ok, jpg = cv2.imencode(".jpg", img)
    assert ok
    jpg_bytes = jpg.tobytes()
    assert jpg_bytes.startswith(b"\xff\xd8\xff")

    png_bytes = ensure_png_bytes(jpg_bytes)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert ensure_png_bytes(png_bytes) is png_bytes

    page = SimpleNamespace(
        viewport_size={"width": 64, "height": 36},
        evaluate=AsyncMock(
            return_value={"data": base64.b64encode(jpg_bytes).decode(), "width": 64, "height": 36, "frames": 12}
        ),
        screenshot=AsyncMock(return_value=png_bytes),
    )
    frames = FrameSource(page, fast_game_capture=True)
    frames._game_clip = AsyncMock(return_value={"x": 0, "y": 0, "width": 64, "height": 36})
    frames._fast_game_png = AsyncMock(return_value=png_bytes)

    captured = await frames.capture(game_only=True)
    assert captured == jpg_bytes
    assert frames.last_capture_source == "video_canvas"
    assert frames.last_game_video_frames == 12
    frames._game_clip.assert_not_awaited()
    frames._fast_game_png.assert_not_awaited()
    page.screenshot.assert_not_awaited()

    assert await frames.capture(game_only=True, include_overlay=True) == png_bytes
    assert frames.last_capture_source == "screenshot"
    assert frames.last_game_video_frames is None
    frames._game_clip.reset_mock()

    # When <video> is unavailable, fall back to CDP PNG then page.screenshot.
    page.evaluate = AsyncMock(return_value=None)
    captured = await frames.capture(game_only=True)
    assert captured == png_bytes
    assert frames.last_capture_source == "cdp_png"
    assert frames.last_game_video_frames is None
    frames._game_clip.assert_awaited_once()

    frames._fast_game_png = AsyncMock(return_value=None)
    captured = await frames.capture(game_only=True)
    assert captured == png_bytes
    assert frames.last_capture_source == "screenshot"


def test_preview_capture_interval_follows_ocr_profile():
    from cloud_nte.runtime.preview import preview_capture_interval

    assert preview_capture_interval(False) == pytest.approx(.1)
    assert preview_capture_interval(True) == pytest.approx(.45)


async def test_preview_capture_uses_video_canvas_without_cdp_screencast():
    import base64

    import cv2
    import numpy as np

    from cloud_nte.runtime.preview import _capture_preview_bytes

    img = np.full((36, 64, 3), (30, 140, 210), dtype=np.uint8)
    ok, jpg = cv2.imencode(".jpg", img)
    assert ok
    jpg_bytes = jpg.tobytes()

    context = SimpleNamespace(new_cdp_session=AsyncMock())
    page = SimpleNamespace(
        evaluate=AsyncMock(return_value=base64.b64encode(jpg_bytes).decode()),
        screenshot=AsyncMock(return_value=b"fallback-jpg"),
    )
    browser = SimpleNamespace(page=page, context=context)

    data = await _capture_preview_bytes(browser, width=960, height=540, quality=60)
    assert data == jpg_bytes
    context.new_cdp_session.assert_not_awaited()
    page.screenshot.assert_not_awaited()

    page.evaluate = AsyncMock(return_value=None)
    fallback = await _capture_preview_bytes(browser, width=960, height=540, quality=60)
    assert fallback == b"fallback-jpg"
    context.new_cdp_session.assert_not_awaited()


async def test_preview_reuses_last_frame_after_a_slow_capture(monkeypatch):
    from cloud_nte.runtime import preview

    requests, replies = queue.Queue(1), queue.Queue(1)
    replies.cancel_join_thread = lambda: None
    captures = iter((b"first-preview", RuntimeError("delayed"), b"first-preview", RuntimeError("lost")))
    now = 10.
    monkeypatch.setattr(preview, "time", SimpleNamespace(monotonic=lambda: now))

    async def capture(*_, **__):
        value = next(captures)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(preview, "_capture_preview_bytes", capture)
    task = asyncio.create_task(preview.serve_frames(SimpleNamespace(page=None), requests, replies, low_cpu=True))
    try:
        requests.put("first")
        first = preview.PreviewFrame(b"first-preview", now)
        assert await asyncio.to_thread(replies.get, True, 2) == ("first", first)
        for now in (10.1, 10.5, 10.6):
            requests.put("cached")
            assert await asyncio.to_thread(replies.get, True, 2) == ("cached", first)
        now = 11.
        requests.put("same pixels")
        assert await asyncio.to_thread(replies.get, True, 2) == (
            "same pixels", preview.PreviewFrame(first.data, now)
        )
        now = 27.
        requests.put("expired")
        assert await asyncio.to_thread(replies.get, True, 2) == ("expired", None)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
