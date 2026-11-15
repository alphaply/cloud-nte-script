"""Feedback-controlled aiming from visible enemy labels and reward waypoints."""

import asyncio
import re
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import VisualGame, normalized_text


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


async def engage_visible_enemy(game: VisualGame, *, initial=False):
    """Short movement only after a combat counter has been confirmed by caller."""
    for _ in range(8 if initial else 3):
        target = await enemy_label(game)
        if target:
            if abs(target.x - 0.5) > 0.12:
                await turn(game, 120 if target.x > 0.5 else -120)
            await game.browser.input.hold("w", 0.5 if initial else 0.25)
            game.current = None
            return True
        if initial:
            await game.browser.input.hold("w", 0.5)
            game.current = None
        else:
            await turn(game, 120, bursts=4)
    return False


async def approach_treasure(game: VisualGame, *, timeout=60):
    """Follow the game's reward waypoint, stopping on a named interaction."""
    deadline = time.monotonic() + timeout
    observations = []
    direction = 1
    while time.monotonic() < deadline:
        interaction = await game.find(
            ["领取纪念品", "领取奖励", "收取奖励"],
            (0.59, 0.38, 0.27, 0.3),
            contains=True,
            fresh=True,
        )
        if interaction:
            return interaction
        markers = await game.markers("treasure", (0.09, 0.15, 0.8, 0.7))
        observations.append(
            [
                {"x": round(hit.x, 3), "y": round(hit.y, 3), "score": round(float(hit.score), 3)}
                for hit in markers
            ]
        )
        if not markers:
            # Effects and the off-screen marker animation can briefly hide the
            # glyph. Keep seeking in the last observed direction, rather than
            # undoing a left turn with a much larger blind right turn.
            await turn(game, direction * 100)
            continue
        target = max(markers, key=lambda hit: hit.score)
        if abs(target.x - 0.5) > 0.08:
            direction = 1 if target.x > 0.5 else -1
            await turn(game, direction * min(100, max(30, abs(target.x - 0.5) * 250)))
        else:
            await game.browser.input.hold("w", 0.45)
            game.current = None
    await game.capture_evidence("treasure_unreachable")
    raise TaskError(
        "treasure_unreachable",
        "未在时限内到达已识别的奖励箱，未消耗体力领奖",
        details={"waypoints": observations[-12:]},
    )
