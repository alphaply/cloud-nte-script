"""Feedback-controlled aiming from visible enemy labels and reward waypoints."""

import asyncio
import re
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.latency import StageLatencyTracker
from cloud_nte.game.movement import DirectionHold, _motion_sample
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


async def engage_visible_enemy(game: VisualGame, *, initial=False):
    """Short movement only after a combat counter has been confirmed by caller."""
    controls = game.browser.input
    if initial and hasattr(controls, "key_down") and hasattr(controls, "key_up"):
        target = await enemy_label(game)
        if target and abs(target.x - 0.5) > 0.12:
            await turn(game, 120 if target.x > 0.5 else -120)
        checkpoint = getattr(game, "checkpoint", None)
        async with DirectionHold(controls, "w") as hold:
            max_walk = 1.6 if not target else 0.9
            while hold.moved < max_walk:
                if checkpoint is not None:
                    await checkpoint()
                lease = min(0.6, max(0.08, max_walk - hold.moved))
                await hold.renew(lease)
                await asyncio.sleep(min(0.25, lease))
                seen = await enemy_label(game)
                if seen:
                    if abs(seen.x - 0.5) > 0.14:
                        await hold.stop()
                        await turn(game, 100 if seen.x > 0.5 else -100)
                        return True
                    if hold.moved >= 0.6:
                        await hold.stop()
                        return True
        game.current = None
        return target is not None

    for _ in range(8 if initial else 3):
        target = await enemy_label(game)
        if target:
            if abs(target.x - 0.5) > 0.12:
                await turn(game, 120 if target.x > 0.5 else -120)
            await _hold_step_or_continuous(game, 0.5 if initial else 0.25)
            return True
        if initial:
            await _hold_step_or_continuous(game, 0.5)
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
    latency = StageLatencyTracker()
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
            "stage_latency_ms": latency.summary(),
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

    async def continuous_run(initial_target, max_seconds: float):
        nonlocal next_interaction, check_after_move
        controls = game.browser.input
        checkpoint = getattr(game, "checkpoint", None)
        last_marker = initial_target
        prev_sample = _motion_sample(getattr(game, "current", None))
        stalled = 0
        async with DirectionHold(controls, "w") as hold:
            while hold.moved < max_seconds and time.monotonic() < deadline:
                if checkpoint is not None:
                    await checkpoint()
                lease = min(0.65, max(0.08, max_seconds - hold.moved))
                await hold.renew(lease)
                await asyncio.sleep(min(0.12, lease))
                if time.monotonic() >= deadline:
                    break
                f_start = time.monotonic()
                f_perf = time.perf_counter()
                frame = await game.frame(fresh=True)
                f_ms = (time.perf_counter() - f_perf) * 1000
                capture_ms.append(f_ms)
                t_detect = time.monotonic()
                markers = await observed_waypoints(game, (0.09, 0.10, 0.82, 0.75), tracker)
                t_after_detect = time.monotonic()
                if not markers or time.monotonic() >= next_interaction:
                    interaction = await read_interaction()
                    next_interaction = time.monotonic() + 0.45
                    if interaction:
                        await hold.stop()
                        latency.record_cycle(
                            t_frame=f_start,
                            t_detect=t_after_detect,
                            t_decide=time.monotonic(),
                            t_input_sent=time.monotonic(),
                            frame_ms=f_ms,
                        )
                        return interaction, last_marker
                sample = _motion_sample(frame)
                if sample is not None and prev_sample is not None:
                    import cv2
                    import numpy as np

                    if float(np.mean(cv2.absdiff(sample, prev_sample))) < 2.2:
                        stalled += 1
                        if stalled >= 4:
                            await hold.stop()
                            decisions.append("continuous_stalled")
                            break
                    else:
                        stalled = 0
                if sample is not None:
                    prev_sample = sample
                if not markers:
                    await hold.stop()
                    break
                last_marker = max(markers, key=lambda hit: hit.score)
                if abs(last_marker.x - 0.5) > 0.12:
                    await hold.stop()
                    break
                latency.record_cycle(
                    t_frame=f_start,
                    t_detect=t_detect + 0.001,
                    t_decide=time.monotonic(),
                    t_input_sent=time.monotonic(),
                    frame_ms=f_ms,
                )
        game.current = None
        check_after_move = True
        return None, last_marker

    while time.monotonic() < deadline:
        t_cycle_start = time.monotonic()
        started = time.perf_counter()
        await game.frame(fresh=True)
        f_ms = (time.perf_counter() - started) * 1000
        capture_ms.append(f_ms)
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
        t_detected = time.monotonic()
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
            latency.record_cycle(
                t_frame=t_cycle_start,
                t_detect=t_detected,
                t_decide=t_detected,
                t_input_sent=time.monotonic(),
                frame_ms=f_ms,
            )
            continue
        target = max(markers, key=lambda hit: hit.score)
        last_target = target
        missing = 0
        controls = game.browser.input
        if abs(target.x - 0.5) > 0.08:
            direction = 1 if target.x > 0.5 else -1
            dx = direction * min(60, max(12, abs(target.x - 0.5) * 180))
            decisions.append(f"aim:{dx:.1f}")
            await turn(game, dx)
            if abs(target.x - 0.5) <= 0.18 and time.monotonic() < deadline:
                decisions.append("approach:0.25")
                await _hold_step_or_continuous(game, 0.25)
                check_after_move = True
            latency.record_cycle(
                t_frame=t_cycle_start,
                t_detect=t_detected,
                t_decide=t_detected,
                t_input_sent=time.monotonic(),
                frame_ms=f_ms,
            )
        elif hasattr(controls, "key_down") and hasattr(controls, "key_up"):
            burst = min(3.0, max(0.3, deadline - time.monotonic()))
            decisions.append(f"approach_continuous:{burst:.2f}")
            interaction, last_target = await continuous_run(target, burst)
            if interaction:
                performance()
                return interaction
        else:
            decisions.append("approach:0.45")
            await controls.hold("w", 0.45)
            game.current = None
            check_after_move = True
            latency.record_cycle(
                t_frame=t_cycle_start,
                t_detect=t_detected,
                t_decide=t_detected,
                t_input_sent=time.monotonic(),
                frame_ms=f_ms,
            )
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
