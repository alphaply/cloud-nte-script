from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist_adapter, heist_survival
from cloud_nte.game.heist_adapter import BrowserRoute
from cloud_nte.game.visual import TextHit


def revive_hits():
    return [TextHit("使用复活道具", .99, .5, .235, .2, .04),
            TextHit("取消", .99, .39, .742, .08, .03),
            TextHit("使用", .99, .61, .742, .08, .03)]


@pytest.fixture
def revival(monkeypatch):
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(heist_survival, "time", SimpleNamespace(monotonic=lambda: clock.now))
    async def sleep(seconds):
        clock.now += seconds
    monkeypatch.setattr(heist_survival.asyncio, "sleep", sleep)
    monkeypatch.setattr(heist_survival, "portrait_state", lambda _: (2, (), ()))
    monkeypatch.setattr(heist_survival, "bar_health", lambda _: (.2, False))
    game = SimpleNamespace(texts=AsyncMock(return_value=revive_hits()),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))),
        capture_evidence=AsyncMock(), tap=AsyncMock(), press=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()))
    return game


async def test_revive_consumes_once_and_confirms_living_target(revival):
    assert await heist_survival.revive_character(revival, 2)
    revival.tap.assert_awaited_once_with(.61, .742, settle=.3)
    assert revival.frame.await_count == 2


async def test_unknown_or_changed_dialog_never_consumes(revival):
    revival.texts.side_effect = [revive_hits(), [TextHit("使用", .99, .61, .742, .08, .03)]]
    assert not await heist_survival.revive_character(revival, 2)
    revival.tap.assert_not_awaited()


async def test_unconfirmed_use_never_repeats_consumption(revival, monkeypatch):
    monkeypatch.setattr(heist_survival, "portrait_state", lambda _: (None, (), ()))
    with pytest.raises(TaskError) as caught:
        await heist_survival.revive_character(revival, 2)
    assert caught.value.code == "heist_revive_unconfirmed"
    assert revival.tap.await_count == 1


async def test_diagnostic_can_record_a_fall_without_consuming_an_item(revival):
    with pytest.raises(TaskError) as caught:
        await heist_survival.revive_character(revival, 2, use_item=False)
    assert caught.value.code == "heist_revive_item_skipped"
    revival.tap.assert_not_awaited()


async def test_low_hp_portrait_never_aborts_the_heist(monkeypatch):
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock(), page=AsyncMock()),
                           ctx=SimpleNamespace(log=Mock()), checkpoint=AsyncMock())
    route = BrowserRoute(game, {"fighters": [3, 4]})
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(
        source="video_tiles", pixels=np.zeros((507, 830, 3), np.uint8), captured_at=1.))
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda _: (4, (True, True, True, False), ()))
    for _ in range(3):
        await route.observe()
    assert route.active_slot == 4 and route.failure is None and route.recovery_task is None
