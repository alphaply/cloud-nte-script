import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.movement import DirectionHold, SpeedEstimate, walk_landmark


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


@pytest.mark.parametrize("speed", [3, 10])
async def test_door_alignment_uses_measured_axes_for_different_speeds(monkeypatch, speed):
    from cloud_nte.game import movement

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
        map_ready=AsyncMock(return_value=True),
        browser=SimpleNamespace(input=controls),
        ctx=SimpleNamespace(log=Mock()),
    )
    await movement.align_landmark(game, "minimap_tower", (88, 142.5))
    assert movement.math.dist(position, (88, 142.5)) <= 1.5
    assert sum(c.args[1] for c in controls.hold.call_args_list) <= 10
