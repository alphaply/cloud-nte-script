"""Feedback-controlled aiming from visible enemy labels and reward waypoints."""

import asyncio
import re
import time

from cloud_nte.game.common.movement import DirectionHold
from cloud_nte.game.common.visual import VisualGame, normalized_text


async def turn(game: VisualGame, dx: float, *, bursts=1):
    for _ in range(bursts):
        await game.checkpoint()
        await game.browser.input.move_relative(max(-120, min(120, dx)), 0)
        await asyncio.sleep(0.06)
    game.current = None


async def enemy_label(game: VisualGame):
    labels = [
        hit
        for hit in await game.texts((0.17, 0.15, 0.68, 0.55), fresh=True)
        if hit.score >= 0.75 and re.fullmatch(r"[Ll][Vv][.·:]?\d{1,3}", normalized_text(hit.text))
    ]
    return min(labels, key=lambda hit: abs(hit.x - 0.5)) if labels else None


async def _hold_step_or_continuous(game: VisualGame, seconds: float) -> None:
    controls = game.browser.input
    if hasattr(controls, "key_down") and hasattr(controls, "key_up"):
        async with DirectionHold(controls, "w") as hold:
            await hold.renew(seconds)
            await asyncio.sleep(seconds)
            await hold.stop()
    else:
        await controls.hold("w", seconds)
    game.current = None


async def engage_visible_enemy(game: VisualGame, *, initial=False, still_active=None):
    """Short movement only after a combat counter has been confirmed by caller."""
    controls = game.browser.input
    if initial and hasattr(controls, "key_down") and hasattr(controls, "key_up"):
        target = await enemy_label(game)
        if target and abs(target.x - 0.5) > 0.12:
            await turn(game, 120 if target.x > 0.5 else -120)
        async with DirectionHold(controls, "w") as hold:
            max_walk = 1.6 if not target else 0.9
            deadline = time.monotonic() + max_walk
            while (remaining := deadline - time.monotonic()) > 0.02:
                await hold.renew(min(1.2, remaining))
                await asyncio.sleep(min(0.65, remaining))
                await game.checkpoint()
        game.current = None
        return target is not None

    for _ in range(8 if initial else 3):
        target = await enemy_label(game)
        if still_active is not None and not still_active():
            return False
        if target:
            if abs(target.x - 0.5) > 0.12:
                await turn(game, 120 if target.x > 0.5 else -120)
            if still_active is not None and not still_active():
                return False
            await _hold_step_or_continuous(game, 0.5 if initial else 0.25)
            return True
        if initial:
            await _hold_step_or_continuous(game, 0.5)
        else:
            for _ in range(4):
                if still_active is not None and not still_active():
                    return False
                await turn(game, 120)
    return False
