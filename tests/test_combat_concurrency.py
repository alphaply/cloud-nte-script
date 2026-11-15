import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game import combat_observer, continuous_combat
from cloud_nte.game.combat_capture import VideoTiles
from cloud_nte.game.combat_hud import CombatHUD, SkillReading
from cloud_nte.routine import CombatConfig


async def test_slow_ocr_does_not_block_new_hud_frames_or_short_attacks(monkeypatch):
    mouse = SimpleNamespace(down=AsyncMock(), up=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(
            input=SimpleNamespace(release=AsyncMock()), page=SimpleNamespace(mouse=mouse)
        ),
        site=SimpleNamespace(require_identity=AsyncMock()),
        ctx=SimpleNamespace(
            combat_party=("测试",), expected_uid="fixture", log=Mock(), emit=Mock()
        ),
    )
    observer = combat_observer.CombatObserver(game)

    async def capture():
        now = time.monotonic()
        return VideoTiles(np.zeros((248, 870, 3), np.uint8), now, now, now, 1, "video_tiles")

    observer.source = SimpleNamespace(capture=capture, close=AsyncMock())
    observer.progress = (0, 1)
    observer.matches = lambda tiles: True
    reading = CombatHUD(
        0,
        1,
        800,
        1000,
        (True,),
        SkillReading(False, None, 0),
        SkillReading(False, None, 0),
        (1, 0, 0, 0),
    )
    monkeypatch.setattr(combat_observer, "observe_fast", lambda tiles: reading)
    ocr_started = asyncio.Event()

    async def slow_read(*args):
        ocr_started.set()
        await asyncio.Event().wait()

    observer.read_tile = slow_read
    observer.request.set()
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)
    task = asyncio.create_task(
        continuous_combat.fight(
            game,
            CombatConfig(auto_dodge=False),
            evidence_prefix="test",
            progress_reader=AsyncMock(return_value=(0, 1)),
            advance=False,
        )
    )
    try:
        await asyncio.wait_for(ocr_started.wait(), 1)
        await asyncio.sleep(0.55)
        assert observer.frames >= 4
        assert mouse.down.await_count >= 3
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert all(t.done() for t in observer.tasks)
    assert mouse.down.await_count == mouse.up.await_count
    game.browser.input.release.assert_awaited_once()
