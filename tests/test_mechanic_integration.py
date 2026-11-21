import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.combat import combat_observer, continuous_combat
from cloud_nte.game.combat.skill_mechanics import Choice, MechanicReading
from cloud_nte.planning.routine import CombatConfig
from tests.test_automatic_combat import hud
from tests.test_combat_signals import frame


@pytest.mark.parametrize("cancel", [False, True])
async def test_takeover_pauses_rotation_but_capture_victory_and_cancellation_continue(
    monkeypatch, cancel
):
    keys = []
    entered = asyncio.Event()

    async def hold(key, seconds):
        keys.append(key)
        entered.set()

    control = SimpleNamespace(hold=hold, release=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=control),
        site=SimpleNamespace(require_identity=AsyncMock()),
        ctx=SimpleNamespace(combat_party=("测试机制",), expected_uid="fixture", log=Mock()),
        capture_evidence=AsyncMock(),
    )
    observer = combat_observer.CombatObserver(game)

    async def capture():
        return frame("idle", time.monotonic())

    observer.source = SimpleNamespace(capture=capture, close=AsyncMock(), set_extra_regions=Mock())
    observer.progress = (0, 1)
    observer.matches = lambda tiles: True
    monkeypatch.setattr(
        combat_observer,
        "observe_fast",
        lambda tiles: replace(hud(e=True, q=True), observed_at=tiles.captured_at),
    )

    async def status():
        await asyncio.Event().wait()

    observer._status = status
    monkeypatch.setattr(continuous_combat, "CombatObserver", lambda game: observer)

    class Adapter:
        regions = {}

        def observe(self, tiles, reading):
            if "ArrowUp" in keys:
                return MechanicReading(tiles.captured_at, normal=True, combo_feedback=True)
            return MechanicReading(
                tiles.captured_at,
                "verified-test",
                choices=(Choice("小贞", available=True, key="ArrowUp", auto_submit=True),),
            )

    monkeypatch.setattr(continuous_combat, "create_adapter", lambda spec, names: Adapter())

    def emit(event):
        if event.get("details", {}).get("kind") == "special_exited":
            observer.outcome = "cleared"

    game.ctx.emit = Mock(side_effect=emit)
    config = CombatConfig(
        auto_dodge=False,
        character_profiles={
            "profiles": [
                {
                    "character": "测试机制",
                    "mechanics": {"e": {"kind": "selection", "interface": "verified-test"}},
                }
            ]
        },
    )
    task = asyncio.create_task(
        continuous_combat.fight(
            game,
            config,
            evidence_prefix="fixture",
            progress_reader=AsyncMock(return_value=(0, 1)),
            advance=False,
        )
    )
    if cancel:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        result = await asyncio.wait_for(task, 3)
        assert result["cleared"] and result["special_entries"] == result["special_exits"] == 1
        assert keys == [
            "e",
            "ArrowUp",
        ]  # No ordinary Q, attacks, or switches while the wheel owns input.
        assert observer.frames >= 4
    assert all(t.done() for t in observer.tasks)
    assert control.release.await_count >= 1
