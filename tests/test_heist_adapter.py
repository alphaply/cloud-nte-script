import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist_adapter
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from scripts.audit_heist_routes import browser_digest

TRACES = json.loads((Path(__file__).parent / "fixtures/heist_route_traces.json").read_text())


@pytest.mark.parametrize("scenario", TRACES["scenarios"],
                         ids=lambda s: f"{s['route']}-{s['method']}-exit{s['exit']}")
async def test_complete_browser_route_matches_pinned_upstream_operations(scenario):
    actual = await browser_digest(scenario["route"], scenario["method"], scenario["exit"])
    assert actual == {key: scenario[key] for key in ("sha256", "operations", "recorded_seconds")}


@pytest.fixture
def route():
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock(), page=AsyncMock()),
                           ctx=SimpleNamespace(log=Mock()), texts=AsyncMock())
    adapter = BrowserRoute(game, {"fighters": [1, 4], "runner": 3, "avoider": 2,
                                  "method": "hotori", "utility": None})
    adapter.last_seen = heist_adapter.time.monotonic()
    adapter.active_slot = 2
    return adapter


@pytest.fixture
def virtual_time(route, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(heist_adapter, "time", SimpleNamespace(monotonic=lambda: clock.now))
    original_sleep = asyncio.sleep

    async def sleep(seconds):
        clock.now += seconds
        route.last_seen = clock.now
        await original_sleep(0)

    monkeypatch.setattr(heist_adapter.asyncio, "sleep", sleep)
    route.last_seen = route.lease = clock.now
    route.controls.hold.side_effect = lambda _, seconds: None
    return clock


async def test_key_interval_throttles_without_extending_recorded_motion(route, virtual_time):
    assert await route.send_key("space", down_time=.06, interval=.25)
    after_first = virtual_time.now
    assert not await route.send_key("space", down_time=.06, interval=.25)
    assert virtual_time.now == after_first
    await route.sleep(.2)
    assert await route.send_key("space", down_time=.06, interval=.25)
    assert route.controls.key_down.await_count == 2
    assert virtual_time.now == pytest.approx(100.32)


async def test_door_retries_until_consumed_without_releasing_unrelated_direction(route, virtual_time):
    route.held = {"w", "d"}
    route.find_interac = AsyncMock(side_effect=[True, True, False])
    assert await route.wait_and_interact(direction="w")
    route.controls.key_up.assert_awaited_once_with("w")
    route.controls.hold.assert_awaited_once_with("f", .06)
    assert route.held == {"d"}
    assert virtual_time.now >= 100.7


async def test_missing_optional_door_returns_to_the_route_branch(route, virtual_time):
    route.find_interac = AsyncMock(return_value=False)
    assert not await route.wait_and_interact(time_out=.1, raise_timeout=False)
    route.controls.hold.assert_not_awaited()
    with pytest.raises(TaskError, match="交互点"):
        await route.wait_and_interact(time_out=.1, raise_timeout=True)


async def test_loot_excludes_lock_time_but_keeps_minimum_walk_and_hold(route, virtual_time):
    route.vision.match = Mock(side_effect=[True] + [False] * 30)
    route.pixels = None
    async def lock_wait(*args, **kwargs):
        await route.sleep(1)
        return True
    route.wait_until = lock_wait
    await route.loot_safes_while_walking(direction="w", min_walk_time=.74, time_out=1.24,
                                        hold=True, send_pick=True)
    assert 103.74 <= virtual_time.now < 103.86
    assert route.held == {"w"}
    assert route.pick
    assert route.controls.key_down.await_count == 2
    route.controls.key_up.assert_awaited_once_with("w")


async def test_ocr_checkpoint_does_not_silently_change_route_movement(route, virtual_time):
    route.held = {"w", "d"}
    route.game.texts.return_value = [SimpleNamespace(text="LG1", score=.99)]
    assert await route.wait_ocr(.04, .23, .17, .28, re.compile("LG1"))
    assert route.held == {"w", "d"}
    route.controls.key_up.assert_not_awaited()


async def test_nonblocking_switch_keeps_route_timing_and_checks_two_new_frames(
        route, virtual_time, monkeypatch):
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels))
    monkeypatch.setattr(heist_adapter, "reference_frame", lambda frame: frame)
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda frame: (3, (True,)*4, ()))
    assert await route.switch_to_runner(check_switched=False) == 3
    assert virtual_time.now == pytest.approx(100.06)
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is None


async def test_quick_pick_waits_then_alternates_scroll_without_renewing_route_lease(route, virtual_time):
    wheels, picked_at = [], []
    route.controls.hold.side_effect = lambda *_: picked_at.append(virtual_time.now)
    async def wheel(_, dy):
        wheels.append(dy)
        if len(wheels) == 6:
            raise asyncio.CancelledError
    route.game.browser.page.mouse.wheel.side_effect = wheel
    await route.send_key_down("f")
    lease = route.lease
    with pytest.raises(asyncio.CancelledError):
        await route.quick_pick()
    assert picked_at[0] >= 100.3
    assert wheels == [120, 120, 120, -120, -120, -120]
    assert route.lease == lease  # Background input cannot keep an abandoned route alive.


async def test_quick_pick_and_explicit_f_cannot_overlap(route):
    entered, release = asyncio.Event(), asyncio.Event()
    in_f, maximum = 0, 0
    async def hold(*_):
        nonlocal in_f, maximum
        in_f += 1
        maximum = max(maximum, in_f)
        entered.set()
        try:
            await release.wait()
        finally:
            in_f -= 1
    route.controls.hold.side_effect = hold
    route.pick = True
    picker = asyncio.create_task(route.quick_pick())
    await asyncio.wait_for(entered.wait(), 1)
    explicit = asyncio.create_task(route.send_key("f"))
    await asyncio.sleep(.01)
    route.pick = False
    release.set()
    await explicit
    picker.cancel()
    await asyncio.gather(picker, return_exceptions=True)
    assert maximum == 1


async def test_watchdog_releases_input_on_capture_failure(route):
    route.held = {"w", "Shift"}
    route.observe = AsyncMock(side_effect=TaskError("video_stalled", "stalled"))
    await route.watch()
    route.controls.release.assert_awaited_once()
    with pytest.raises(TaskError, match="stalled"):
        route.check()


async def test_cancellation_joins_background_tasks_and_releases_all_input(route):
    route.observe = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        async with route:
            await route.send_key_down("w")
            await route.send_key_down("f")
            raise asyncio.CancelledError
    assert route.monitor.done() and route.picker.done()
    assert not route.pick and not route.held
    route.controls.release.assert_awaited()


@pytest.mark.parametrize("name", ["confirm_btn_1", "confirm_btn_2"])
@pytest.mark.parametrize("width", [1920, 2560])
def test_confirmation_is_found_only_inside_the_known_dialog_region(name, width):
    vision = HeistVision()
    pixels = np.full((width*9//16, width, 3), 150, dtype=np.uint8)
    template = cv2.resize(vision.templates[name], None, fx=width/2560, fy=width/2560)
    h, w = template.shape[:2]
    x, y = round(width*.65), round(pixels.shape[0]*.62)
    pixels[y:y+h, x:x+w] = template
    center = vision.confirm_center(pixels, (.6465, .6125, .7047, .7049))
    assert center == pytest.approx(((x+w/2)/width, (y+h/2)/pixels.shape[0]), abs=.002)
    assert vision.confirm_center(pixels, (.5359, .8139, .5852, .9062)) is None
    assert vision.confirm_center(np.zeros_like(pixels), (.6465, .6125, .7047, .7049)) is None


async def test_extraction_confirms_once_and_requires_return_to_world(monkeypatch):
    from cloud_nte.game import heist

    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), wait_text=AsyncMock(),
                           capture_evidence=AsyncMock(), texts=AsyncMock(return_value=[]),
                           wait_map=AsyncMock())
    confirm = AsyncMock()
    monkeypatch.setattr(heist, "confirm_heist_dialog", confirm)
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=False))
    assert await heist.extract(game) == {}
    confirm.assert_awaited_once_with(game, heist.EXTRACT_CONFIRM)
    game.wait_map.assert_awaited_once()
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=True))
    with pytest.raises(TaskError, match="不计入成功"):
        await heist.extract(game)
