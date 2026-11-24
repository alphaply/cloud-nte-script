import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.combat import combat_observer, continuous_combat
from cloud_nte.game.combat.combat_capture import VideoTiles
from cloud_nte.game.combat.combat_hud import CombatHUD, SkillReading
from cloud_nte.planning.routine import CombatConfig


@pytest.mark.parametrize("camera_busy", [False, True])
async def test_slow_ocr_does_not_block_new_hud_frames_or_short_attacks(monkeypatch, camera_busy):
    mouse = SimpleNamespace(down=AsyncMock(), up=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(
            input=SimpleNamespace(release=AsyncMock()), page=SimpleNamespace(mouse=mouse, evaluate=AsyncMock(return_value=dict(locked=True, target='gamePlayLayer')))
        ),
        site=SimpleNamespace(require_identity=AsyncMock()),
        ctx=SimpleNamespace(
            combat_party=("测试",), expected_uid="fixture", log=Mock(), emit=Mock()
        ),
    )
    observer = combat_observer.CombatObserver(game)
    if camera_busy:
        observer.input_lock = asyncio.Lock()
        await observer.input_lock.acquire()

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

    # Counter and health reads share this boundary after counter parsing was unified.
    observer.read_pixels = slow_read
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
        if camera_busy:
            await asyncio.sleep(.3)
            assert observer.frames >= 2
            mouse.down.assert_not_awaited()
            observer.input_lock.release()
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


async def test_recovery_read_reacquires_latest_hud_before_deciding(monkeypatch):
    from dataclasses import replace

    from cloud_nte.game.combat import automatic_combat
    from tests.test_automatic_combat import hud

    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(combat_party=("测试",), log=Mock(), emit=Mock()),
        capture_evidence=AsyncMock(),
    )
    now = time.monotonic()
    tiles = SimpleNamespace(captured_at=now, source="video_tiles", frame_id=now)
    observer = SimpleNamespace(
        check=Mock(),
        start=AsyncMock(),
        close=AsyncMock(),
        latest=tiles,
        hud=replace(hud(e=True), observed_at=now),
        gate=True,
        outcome=None,
        frames=1,
        first_at=now,
        last_at=now,
        latencies=[],
        recognition_ms=[],
        ocr_calls=0,
        progress=(0, 1),
    )
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)

    async def delayed_update(self, *_):
        await asyncio.sleep(0.4)
        at = time.monotonic()
        observer.latest = SimpleNamespace(captured_at=at, source="video_tiles", frame_id=at)
        # E was ready before the blocking read; the new frame says it isn't.
        observer.hud = replace(hud(e=False, q=False), observed_at=at)

    monkeypatch.setattr(continuous_combat.CombatResume, "update", delayed_update)

    async def execute(game, decision):
        assert decision.kind == "attack"
        observer.outcome = "cleared"

    monkeypatch.setattr(automatic_combat, "execute_input", execute)
    result = await continuous_combat.fight(
        game,
        CombatConfig(auto_dodge=False),
        evidence_prefix="fresh",
        progress_reader=AsyncMock(return_value=(0, 1)),
        advance=False,
    )
    assert result["attack_clicks"] == 1 and result["skill_inputs"] == 0
    assert result["performance"]["hud_to_input_ms"]["p95"] < 350


async def test_boss_transition_pauses_inputs_keeps_frames_and_resumes_on_new_stage(monkeypatch):
    from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver
    from tests.test_automatic_combat import hud

    mouse = SimpleNamespace(down=AsyncMock(), up=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(
            input=SimpleNamespace(release=AsyncMock()), page=SimpleNamespace(mouse=mouse, evaluate=AsyncMock(return_value=dict(locked=True, target='gamePlayLayer')))
        ),
        site=SimpleNamespace(require_identity=AsyncMock()),
        ctx=SimpleNamespace(
            combat_party=("测试",), expected_uid="fixture", log=Mock(), emit=Mock()
        ),
    )
    observer = HunterObserver(game, "音霸魔王")
    visible = True

    async def capture():
        now = time.monotonic()
        return VideoTiles(np.zeros((333, 870, 3), np.uint8), now, now, now, 1, "video_tiles")

    async def status():
        await asyncio.Event().wait()

    async def until(predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.02)

    observer.source = SimpleNamespace(capture=capture, close=AsyncMock())
    observer._status = status
    observer.matches = lambda _: visible
    observer.needs_reference = lambda: False
    observer.progress = (0, 1)
    monkeypatch.setattr(combat_observer, "observe_fast", lambda _: hud(e=False, q=False))
    task = asyncio.create_task(
        continuous_combat.fight(
            game,
            CombatConfig(auto_dodge=False),
            evidence_prefix="phase",
            progress_reader=AsyncMock(return_value=(0, 1)),
            advance=False,
            observer=observer,
        )
    )
    try:
        await until(lambda: mouse.down.await_count >= 3)
        visible = False
        await until(lambda: not observer.gate)
        await asyncio.sleep(0.2)  # Let the already-issued short action release.
        attacks, frames = mouse.down.await_count, observer.frames
        await asyncio.sleep(0.3)
        assert mouse.down.await_count == attacks
        assert observer.frames > frames and observer.outcome is None
        visible = True
        await until(lambda: mouse.down.await_count > attacks)
        assert observer.encounter.resumptions == 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert mouse.down.await_count == mouse.up.await_count
    game.browser.input.release.assert_awaited_once()
    assert all(t.done() for t in observer.tasks)
