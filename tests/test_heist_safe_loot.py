import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.heist_routes import browser, vision
from cloud_nte.game.heist_routes.vision_interaction import selected_interaction


def make_route():
    game = SimpleNamespace(browser=SimpleNamespace(page=Mock(), input=Mock()), ctx=Mock())
    return browser.BrowserHeist(game, {"route": "B", "fighters": [2, 4]})


@pytest.fixture(scope="module")
def wp4_frames():
    path = Path(__file__).parent / "fixtures/heist_lg1/wp4_safe_cues.webp"
    return [{"lock": image[:233, :300], "prompt": image[:, 300:]}
            for image in np.vsplit(cv2.imread(str(path)), 4)]


def test_wp4_safe_starts_between_prompt_frames_and_then_drops_loot(wp4_frames):
    assert [vision.lock_active(frame["lock"]) for frame in wp4_frames] == [False, True, False, False]
    assert not any(vision.match(frame["prompt"], "heist_interac_lock_pick") for frame in wp4_frames)
    assert [bool(selected_interaction(frame["prompt"])) for frame in wp4_frames] == [False, False, True, False]


@pytest.mark.parametrize("onset", [1.9, 2.46], ids=["during-walk", "last-F-before-stopping"])
async def test_wp4_safe_preserves_movement_time_and_picks_drop_before_leaving(monkeypatch, wp4_frames, onset):
    route = make_route()
    route.pick_at = 0
    now = 0.
    keys = []

    async def advance(seconds=.1):
        nonlocal now
        now += max(seconds, 0)

    async def tiles():
        # Four seconds at the dial, then the drop remains selected for .8s.
        phase = 0 if now < onset else 1 if now < onset + 4 else 2 if now < onset + 4.8 else 3
        return SimpleNamespace(tile=wp4_frames[phase].__getitem__)

    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: now, perf_counter=lambda: now))
    route.tiles = tiles
    route.sleep = advance
    route.next_frame = advance
    route.send_key_down = AsyncMock(side_effect=lambda key: keys.append(("down", key, now)))
    route.send_key_up = AsyncMock(side_effect=lambda key: keys.append(("up", key, now)))
    await route.loot_safes_while_walking(direction="s", time_out=2.37)
    assert keys[0][:2] == ("down", "s")
    assert keys[-1][:2] == ("up", "s")
    assert 2.37 <= sum(released[2] - pressed[2] for pressed, released in zip(keys[::2], keys[1::2])) <= 2.5
    assert now >= onset + 4.8
    assert [e["action"] for e in route.recent] == ["safe_unlock_started", "safe_unlock_finished"]
    if onset < 2.37:
        assert keys[1][2] < onset + .2
        assert keys[2][2] >= onset + 4.8
    else:
        assert len(keys) == 2


async def test_safe_prompt_without_animation_cannot_complete_a_loot():
    route = make_route()
    route.send_key_up = AsyncMock()
    route.send_key_down = AsyncMock()
    route.safe_prompt = AsyncMock(return_value=True)
    route.is_lock_pick_active = AsyncMock(return_value=False)
    route.wait_until = AsyncMock(return_value=False)
    with pytest.raises(browser.AbortException, match="撬锁未启动"):
        await route.loot_safes_while_walking(direction="s", time_out=2.37)
    route.send_key_up.assert_awaited_once_with("s")
    with pytest.raises(browser.AbortException, match="等待保险箱超时"):
        await route.wait_for_safe_loot(raise_timeout=True)
    assert not route.recent


async def test_quick_pick_matches_native_scroll_down_then_up(monkeypatch):
    route = make_route()
    times = iter(range(10))
    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: next(times)))
    route.pick_at = 0
    route.tap_key = AsyncMock()
    deltas = []

    async def wheel(x, delta):
        assert x == 0
        deltas.append(delta)
        if len(deltas) == 6:
            raise asyncio.CancelledError

    route.page.mouse.wheel = wheel
    with pytest.raises(asyncio.CancelledError):
        await route.quick_pick()
    assert deltas == [100] * 3 + [-100] * 3
    assert all(call.args == ("f", .002) for call in route.tap_key.await_args_list)


async def test_releasing_f_during_wheel_dispatch_stops_quick_pick():
    route = make_route()
    route.pick_at = 0
    route.tap_key = AsyncMock()
    wheel_in_flight = asyncio.Event()
    wheel_completed = asyncio.Event()

    async def wheel(*_):
        wheel_in_flight.set()
        await wheel_completed.wait()

    route.page.mouse.wheel = wheel
    pickup = asyncio.create_task(route.quick_pick())
    try:
        await asyncio.wait_for(wheel_in_flight.wait(), timeout=1)
        release = asyncio.create_task(route.send_key_up("f"))
        await asyncio.sleep(0)
        wheel_completed.set()
        await asyncio.wait_for(release, timeout=1)
        assert route.pick_at is None
        assert route.recent[-1]["action"] == "pick_end"
    finally:
        pickup.cancel()
        await asyncio.gather(pickup, return_exceptions=True)
