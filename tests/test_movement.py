import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.movement import DirectionHold, SpeedEstimate, walk_landmark
from cloud_nte.runtime.browser import TaskError


async def test_direction_lease_holds_once_and_releases_on_timeout_and_cancel():
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    async with DirectionHold(controls, "w") as hold:
        await hold.renew(0.1)
        await hold.renew(0.1)
        controls.key_down.assert_awaited_once_with("w")
        await asyncio.sleep(0.15)
        controls.key_up.assert_awaited_once_with("w")
        assert not hold.held
    controls.key_up.assert_awaited_once()
    with pytest.raises(asyncio.CancelledError):
        async with DirectionHold(controls, "a") as hold:
            await hold.renew(1)
            raise asyncio.CancelledError
    assert controls.key_up.call_args.args == ("a",)


def test_speed_estimate_adapts_without_accepting_teleport_jumps():
    speed = SpeedEstimate()
    speed.observe((0, 0), (10, 0), 0.5)
    slow = speed.lease(10)
    speed.observe((10, 0), (30, 0), 0.5)
    assert speed.lease(10) < slow
    previous = speed.speed
    speed.observe((30, 0), (500, 0), 0.5)
    assert speed.speed == previous


async def test_exit_during_watchdog_release_waits_for_physical_key_up():
    release_started, release_finished = asyncio.Event(), asyncio.Event()

    async def delayed_release(key):
        release_started.set()
        await asyncio.sleep(0.05)
        release_finished.set()

    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock(side_effect=delayed_release))
    async with DirectionHold(controls, "w") as hold:
        await hold.renew(0.05)
        await asyncio.wait_for(release_started.wait(), 1)
    assert release_finished.is_set()
    assert not hold.held
    controls.key_up.assert_awaited_once_with("w")


async def test_continuous_route_releases_on_loss_without_another_input():
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        ctx=SimpleNamespace(log=Mock()),
        map_ready=AsyncMock(return_value=True),
        markers=AsyncMock(side_effect=[[SimpleNamespace(x=0.1, y=0.2, score=0.99)], []]),
        current=None,
    )
    with pytest.raises(TaskError) as error:
        await walk_landmark(game, "minimap_tower", (100, 100, 110, 110), "w")
    assert error.value.code == "route_landmark_missing"
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")


async def test_continuous_route_keeps_holding_until_landmark_appears(monkeypatch):
    from cloud_nte.game.common import movement

    clock = [0.0]
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        clock[0] += seconds
        await real_sleep(0)

    monkeypatch.setattr(movement.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(movement.time, "monotonic", lambda: clock[0])

    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    # Landmark only appears after > 4.5s of continuous holding (more than old 3s cap).
    calls = [0]

    async def markers(*args, **kwargs):
        calls[0] += 1
        if clock[0] >= 4.5:
            return [SimpleNamespace(x=105 / 1920, y=105 / 1080, score=0.99)]
        return []

    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        ctx=SimpleNamespace(log=Mock()),
        map_ready=AsyncMock(return_value=True),
        capture_evidence=AsyncMock(),
        markers=markers,
        current=None,
    )
    await walk_landmark(game, "minimap_bookshop", (100, 100, 110, 110), "a", missing_limit=12)
    controls.key_down.assert_awaited_once_with("a")
    controls.key_up.assert_awaited_once_with("a")


@pytest.mark.parametrize("speed", [3, 10])
async def test_door_alignment_uses_measured_axes_for_different_speeds(monkeypatch, speed):
    from cloud_nte.game.common import movement

    position = [80.0, 150.0]
    vectors = {"w": (-speed, 0), "s": (speed, 0), "d": (0, speed), "a": (0, -speed)}

    async def hold(key, seconds):
        assert key != "Shift"
        position[:] = [p + v * seconds for p, v in zip(position, vectors[key])]

    async def markers(*args, **kwargs):
        return [SimpleNamespace(x=position[0] / 1920, y=position[1] / 1080)]

    monkeypatch.setattr(movement, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    controls = SimpleNamespace(hold=AsyncMock(side_effect=hold))
    game = SimpleNamespace(
        markers=markers,
        map_ready=AsyncMock(return_value=False),
        wait_map=AsyncMock(),
        browser=SimpleNamespace(input=controls),
        ctx=SimpleNamespace(log=Mock()),
    )
    await movement.align_landmark(game, "minimap_tower", (88, 142.5))
    assert game.wait_map.await_count == controls.hold.await_count
    game.wait_map.assert_awaited_with(timeout=3)
    assert movement.math.dist(position, (88, 142.5)) <= 1.5
    assert sum(c.args[1] for c in controls.hold.call_args_list) <= 10



@pytest.mark.asyncio
async def test_hold_forward_until_releases_key_on_match_stall_and_cancel(monkeypatch):
    import asyncio

    import numpy as np

    from cloud_nte.game.common import movement

    clock = [0.0]
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        clock[0] += seconds
        await real_sleep(0)

    monkeypatch.setattr(movement.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(movement, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    events = []
    controls = SimpleNamespace(
        key_down=AsyncMock(side_effect=lambda k: events.append(("down", k))),
        key_up=AsyncMock(side_effect=lambda k: events.append(("up", k))),
    )
    frames = [
        SimpleNamespace(pixels=np.full((64, 64, 3), 20, dtype=np.uint8)),
        SimpleNamespace(pixels=np.full((64, 64, 3), 80, dtype=np.uint8)),
        SimpleNamespace(pixels=np.full((64, 64, 3), 140, dtype=np.uint8)),
    ]
    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        frame=AsyncMock(side_effect=frames),
    )
    calls = [0]

    async def probe(frame):
        calls[0] += 1
        return "hit" if calls[0] >= 3 else None

    result = await movement.hold_forward_until(game, probe, max_seconds=3.0, poll_seconds=0.1)
    assert result.status == "matched"
    assert result.value == "hit"
    assert ("down", "w") in events and ("up", "w") in events

    events.clear()
    same_frame = SimpleNamespace(pixels=np.full((64, 64, 3), 50, dtype=np.uint8))
    game_stalled = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        frame=AsyncMock(return_value=same_frame),
    )
    stalled = await movement.hold_forward_until(
        game_stalled, AsyncMock(return_value=None), max_seconds=5.0, poll_seconds=0.1, stall_limit=2
    )
    assert stalled.status == "stalled"
    assert ("up", "w") in events

    events.clear()
    moving_idx = [0]

    async def moving_frame(fresh=True):
        moving_idx[0] += 1
        return SimpleNamespace(pixels=np.full((64, 64, 3), (moving_idx[0] * 30) % 255, dtype=np.uint8))

    async def cancelling_probe(_frame):
        if moving_idx[0] >= 2:
            raise asyncio.CancelledError()
        return None

    game_cancel = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        frame=moving_frame,
    )
    with pytest.raises(asyncio.CancelledError):
        await movement.hold_forward_until(game_cancel, cancelling_probe, max_seconds=5.0, poll_seconds=0.1)
    assert events[-1] == ("up", "w")
