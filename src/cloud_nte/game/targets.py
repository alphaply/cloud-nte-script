"""Feedback-controlled aiming from visible enemy labels and reward waypoints."""

import asyncio
import re
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.treasure import TreasureTracker, observed_waypoints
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
    decisions = []
    direction = 1
    last_target = None
    missing = 0
    searches = 0
    tracker = TreasureTracker()
    next_interaction = 0
    check_after_move = False
    capture_ms = []
    interaction_ms = []
    navigation_started = time.monotonic()

    def performance():
        summary = {
            "elapsed_seconds": round(time.monotonic() - navigation_started, 2),
            "frames": len(capture_ms),
            "capture_ms": round(sum(capture_ms), 1),
            "interaction_checks": len(interaction_ms),
            "interaction_ocr_ms": round(sum(interaction_ms), 1),
            "shape_ms": round(tracker.shape_ms, 1),
            "distance_ocr_ms": round(tracker.distance_ms, 1),
            "distance_checks": tracker.distance_checks,
            "local_searches": tracker.local_searches,
            "global_searches": tracker.global_searches,
            "tracked_frames": tracker.tracked_frames,
        }
        game.treasure_navigation_performance = summary
        return summary

    async def read_interaction():
        started = time.perf_counter()
        interaction = await game.find(
            ["领取纪念品", "领取奖励", "收取奖励"],
            (0.59, 0.38, 0.27, 0.3),
            contains=True,
        )
        interaction_ms.append((time.perf_counter() - started) * 1000)
        return interaction

    while time.monotonic() < deadline:
        started = time.perf_counter()
        await game.frame(fresh=True)
        capture_ms.append((time.perf_counter() - started) * 1000)
        # A short step can enter (and the next step leave) interaction range.
        # Recheck this new frame before another step; only turning is throttled.
        if check_after_move or time.monotonic() >= next_interaction:
            interaction = await read_interaction()
            next_interaction = time.monotonic() + 1.5
            check_after_move = False
            if interaction:
                performance()
                return interaction
        if time.monotonic() >= deadline:
            decisions.append("deadline_no_more_input")
            break
        markers = await observed_waypoints(game, (0.09, 0.10, 0.82, 0.75), tracker)
        observations.append(
            [
                {"x": round(hit.x, 3), "y": round(hit.y, 3), "score": round(float(hit.score), 3)}
                for hit in markers
            ]
        )
        # Screenshot/OCR can finish after the input budget. Never send another
        # movement merely because this iteration began before its deadline.
        if time.monotonic() >= deadline:
            decisions.append("deadline_no_more_input")
            break
        if not markers:
            missing += 1
            if missing <= 2:
                # Do not turn on a missing frame immediately after aiming. The
                # camera may already be aligned while the small glyph fades.
                decisions.append("reobserve_without_input")
                await asyncio.sleep(0.1)
                continue
            if last_target is not None:
                # Search a bounded neighbourhood of the last aim, rather than
                # doing repeated blind 100px turns around the whole arena.
                sweep = (20, -40, 60, -80)
                if missing - 3 >= len(sweep):
                    decisions.append("lost_waypoint_stop")
                    break
                dx = direction * sweep[missing - 3]
            else:
                searches += 1
                if searches > 18:
                    decisions.append("search_limit_stop")
                    break
                dx = direction * 50
            decisions.append(f"reacquire:{dx}")
            await turn(game, dx)
            continue
        target = max(markers, key=lambda hit: hit.score)
        last_target = target
        missing = 0
        if abs(target.x - 0.5) > 0.08:
            direction = 1 if target.x > 0.5 else -1
            dx = direction * min(60, max(12, abs(target.x - 0.5) * 180))
            decisions.append(f"aim:{dx:.1f}")
            await turn(game, dx)
            if abs(target.x - 0.5) <= 0.18 and time.monotonic() < deadline:
                # A fresh confirmed target with a moderate bearing allows a
                # short forward step after aiming. Do not spend many OCR cycles
                # fine-tuning .60 -> .59 -> .58 without closing any distance.
                decisions.append("approach:0.25")
                await game.browser.input.hold("w", 0.25)
                game.current = None
                check_after_move = True
        else:
            decisions.append("approach:0.45")
            await game.browser.input.hold("w", 0.45)
            game.current = None
            check_after_move = True
    if check_after_move:
        # The final allowed step may itself expose the interaction. Permit one
        # fresh read-only confirmation, never another search, turn or step.
        started = time.perf_counter()
        await game.frame(fresh=True)
        capture_ms.append((time.perf_counter() - started) * 1000)
        interaction = await read_interaction()
        decisions.append("final_step_readback")
        if interaction:
            performance()
            return interaction
    await game.capture_evidence("treasure_unreachable")
    raise TaskError(
        "treasure_unreachable",
        "未在时限内到达已识别的奖励箱，未消耗体力领奖",
        details={
            "waypoints": observations[-12:],
            "decisions": decisions[-12:],
            "performance": performance(),
        },
    )
