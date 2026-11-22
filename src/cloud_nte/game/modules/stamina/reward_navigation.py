"""Approach a visible reward with continuous, distance-aware WASD movement."""

import asyncio
import time
from contextlib import AsyncExitStack, suppress

import cv2
import numpy as np

from cloud_nte.game.common.latency import StageLatencyTracker
from cloud_nte.game.common.movement import DirectionHold, _motion_sample
from cloud_nte.game.common.targets import turn
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.stamina.treasure import (
    TreasureTracker,
    interaction_key_visible,
    observed_waypoints,
    prompt_visible,
    waypoint_distance,
)
from cloud_nte.runtime.browser import TaskError

REWARD_PROMPTS = ("领取纪念品", "领取奖励", "收取奖励")
PROMPT_REGION = (0.58, 0.38, 0.28, 0.30)
WAYPOINT_REGION = (0.09, 0.10, 0.82, 0.81)
REVERSE_DIRECTION = {"w": "s", "s": "w", "a": "d", "d": "a"}


def movement_lease(metres, marker):
    """The lease bounds unobserved movement; renewing it does not resend keyDown."""
    limit = .4 if marker.y >= .62 else 1.2
    if metres is None:
        return min(limit, .9)
    return min(limit, max(.24, (metres - 1.8) / 6.0))


def drop_pointer(frame, marker):
    """Horizontal bearing of the small white triangle beside an off-screen drop."""
    if not hasattr(frame, "pixels"):
        return None
    scale = frame.width / 1920
    x, y = round(marker.x * frame.width), round(marker.y * frame.height)
    radius = round(35 * scale)
    left, top = max(0, x-radius), max(0, y-radius)
    crop = frame.pixels[top:y+radius+1, left:x+radius+1]
    white = cv2.inRange(crop, (175, 175, 175), (255, 255, 255))
    for contour in cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if not 22 * scale**2 <= cv2.contourArea(contour) <= 85 * scale**2:
            continue
        polygon = cv2.approxPolyDP(contour, .08 * cv2.arcLength(contour, True), True)
        if len(polygon) != 3:
            continue
        cx, cy = polygon[:, 0].mean(axis=0)
        dx, dy = cx + left - x, cy + top - y
        if 15 * scale <= np.hypot(dx, dy) <= 31 * scale:
            return float(dx / scale)
    return None


def near_direction(marker, side, previous):
    # OK-NTE uses vertical hysteresis after horizontal alignment. Very low
    # cloud markers can drift laterally when they point behind the avatar.
    behind_at = {"s": .58, "w": .70}.get(previous, .68)
    horizontal_range = .23 if marker.y >= .78 else .15
    if marker.y >= behind_at and abs(marker.x - .5) <= horizontal_range:
        return "s"
    return side or "w"


async def instance_prompt(game):
    return await game.find(list(REWARD_PROMPTS), PROMPT_REGION, contains=False, score=0.85)


async def confirm_prompt(game, read_prompt=instance_prompt):
    """Read again after releasing movement; the interaction range can be transient."""
    previous = getattr(game, "last_video", None)
    for _ in range(3):
        await game.frame(fresh=True)
        current = getattr(game, "last_video", None)
        if previous is None or current is None or all(a > b for a, b in zip(current, previous)):
            return await read_prompt(game)
    return None


async def open_reward_panel(game, interaction, *, read_prompt=instance_prompt, settle=0.4,
                            allowed=None):
    await game.browser.input.release()
    confirmed = await confirm_prompt(game, read_prompt)
    if not confirmed or normalized_text(confirmed.text) != normalized_text(interaction.text):
        raise TaskError("reward_prompt_lost", "松键后奖励交互已消失，未发送 F")
    if allowed is not None and normalized_text(confirmed.text) not in allowed:
        raise TaskError("reward_interaction_unverified", "此奖励交互的费用边界待确认，未发送 F")
    await game.press("f", settle=settle)


async def approach_marker(game, locate, read_prompt, *, timeout, error_code, tracker=None,
                          confirm_twice=False, align_camera=False, sweep_when_lost=False, check_scene=None):
    started = time.monotonic()
    deadline = started + timeout
    latency = StageLatencyTracker()
    controls = game.browser.input
    observations, decisions = [], []
    interaction_checks = 0
    interaction_ms = 0.0
    misses = stalls = searches = 0
    search_direction = 1
    # Prefer short checks around the last bearing. Only a missing target
    # justifies the wider, bounded sweep used to recover a hidden waypoint.
    search_steps = (22, -44, 66, -88, 110, -120, 77, 120, 120, 120, 120, 120, 120)
    last_sample = None
    last_video = getattr(game, "last_video", None)
    metres = None
    distance_task = None
    distance_at = None
    distance_due = 0.0
    prompt_due = 0.0
    travelled = False
    active_side = None
    near = False
    near_step_pending = False
    last_step = None
    reverse_steps = 0
    rear_anchor = None
    rear_steps = 0
    rear_turn_used = False
    rear_recheck = 0
    camera_search = None

    async def read():
        nonlocal interaction_checks, interaction_ms
        begin = time.monotonic()
        interaction_checks += 1
        try:
            return await read_prompt(game)
        finally:
            interaction_ms += (time.monotonic() - begin) * 1000

    async def read_distance(frame, marker):
        return frame.captured_at, await waypoint_distance(game, frame, marker, tracker)

    try:
        async with AsyncExitStack() as stack:
            holds = {
                key: await stack.enter_async_context(DirectionHold(controls, key))
                for key in "wasd"
            }
            while time.monotonic() < deadline:
                capture_started = time.monotonic()
                frame = await game.frame(fresh=True)
                arrived = time.monotonic()
                video = getattr(game, "last_video", None)
                moving = any(hold.held for hold in holds.values())
                if video is not None and last_video is not None and (
                    video[0] <= last_video[0] or video[1] <= last_video[1]
                ):
                    if moving:
                        raise TaskError("video_stalled", "接近奖励时没有新解码帧，已松开方向键")
                    continue
                last_video = video
                if check_scene and not check_scene(frame):
                    for hold in holds.values():
                        await hold.stop()
                    continue
                has_bubble = interaction_key_visible(frame) or prompt_visible(frame)
                if has_bubble or (not moving and arrived >= prompt_due) or misses == 1:
                    if has_bubble:
                        for hold in holds.values():
                            await hold.stop()
                        decisions.append("prompt_stop")
                    hit = await read()
                    prompt_due = time.monotonic() + 0.85
                    if hit:
                        for hold in holds.values():
                            await hold.stop()
                        if not confirm_twice:
                            return hit
                        confirmed = await confirm_prompt(game, lambda _: read())
                        if confirmed and confirmed.text == hit.text:
                            return confirmed
                        continue

                if time.monotonic() >= deadline:
                    break
                sample = _motion_sample(frame)
                if (moving or near_step_pending) and sample is not None and last_sample is not None:
                    changed = float(np.mean(cv2.absdiff(sample, last_sample))) >= 2.2
                    if changed:
                        latency.confirm_effect(arrived)
                    stalls = 0 if changed else stalls + 1
                    if stalls >= 4:
                        decisions.append("movement_stalled")
                        break
                near_step_pending = False
                last_sample = sample
                marker = await locate(frame)
                detected = time.monotonic()
                if detected >= deadline:
                    break
                if not marker:
                    if align_camera or sweep_when_lost:
                        for hold in holds.values():
                            await hold.stop()
                        if getattr(locate, "pending", False):
                            decisions.append("verify_drop_candidate")
                            continue
                    if rear_recheck:
                        rear_recheck -= 1
                        if not rear_recheck:
                            decisions.append("rear_bearing_unresolved")
                            break
                        continue
                    rear_anchor = None
                    rear_steps = 0
                    misses += 1
                    if misses < 2:
                        continue
                    for hold in holds.values():
                        await hold.stop()
                    active_side = None
                    metres = None
                    if not align_camera and near and last_step and reverse_steps < 2 and misses == 2:
                        key = REVERSE_DIRECTION[last_step]
                        last_step = None
                        reverse_steps += 1
                        decisions.append(f"lost_near_reverse:{key}")
                        await holds[key].renew(min(.16, deadline - time.monotonic()))
                        await asyncio.sleep(min(.16, max(0, deadline - time.monotonic())))
                        await holds[key].stop()
                        await asyncio.sleep(min(.20, max(0, deadline - time.monotonic())))
                        continue
                    if misses < 3:
                        continue
                    if (align_camera or sweep_when_lost) and hasattr(frame, "pixels"):
                        from cloud_nte.game.modules.overworld.overworld_field import (
                            CameraSweep,
                            minimap,
                        )

                        mini = minimap(cv2.resize(frame.pixels, (1920, 1080)))
                        if camera_search is None:
                            camera_search = CameraSweep(mini, search_direction)
                        else:
                            camera_search.observe(mini)
                        if camera_search.complete or camera_search.attempts >= 18:
                            decisions.append("full_drop_search_exhausted")
                            break
                        await camera_search.step(game)
                        decisions.append(f"search_drop_turn:{camera_search.attempts}:{camera_search.degrees:.0f}deg")
                        continue
                    if searches == len(search_steps):
                        decisions.append("search_limit_stop")
                        break
                    dx = search_direction * search_steps[searches]
                    searches += 1
                    decisions.append(f"reacquire:{dx}")
                    await turn(game, dx)
                    continue

                if align_camera and misses:
                    searches = 0
                misses = 0
                camera_search = None
                offset = marker.x - 0.5
                pointer = drop_pointer(frame, marker) if align_camera else None
                if align_camera and (pointer is not None or abs(offset) > .045):
                    for hold in holds.values():
                        await hold.stop()
                    if abs(offset) > .045:
                        search_direction = 1 if offset > 0 else -1
                    elif pointer is not None and abs(pointer) > 4:
                        search_direction = 1 if pointer > 0 else -1
                    dx = search_direction * (120 if pointer is not None else
                                             int(np.clip(abs(offset) * 450, 16, 120)))
                    await turn(game, dx)
                    decisions.append(f"align_drop:{dx}")
                    active_side = None
                    continue
                if abs(offset) >= 0.08:
                    search_direction = 1 if offset > 0 else -1
                if distance_task and distance_task.done():
                    distance_frame, distance = distance_task.result()
                    if distance is not None:
                        metres, distance_at = distance, distance_frame
                    distance_task = None
                if distance_at is not None and arrived - distance_at > 1.6:
                    metres = None
                if tracker is not None and tracker.distance_frame is frame:
                    metres, distance_at = tracker.metres, frame.captured_at
                    distance_due = arrived + 1.5
                if (tracker is not None or align_camera) and distance_task is None and arrived >= distance_due and marker.y < .74 and hasattr(frame, "pixels"):
                    distance_due = arrived + (1.0 if marker.y >= 0.62 else 1.5)
                    distance_task = asyncio.create_task(read_distance(frame, marker))
                if rear_recheck:
                    if marker.y < .78 or metres is not None:
                        rear_recheck = 0
                        near = marker.y >= .60 or (metres is not None and metres <= 10)
                    else:
                        rear_recheck -= 1
                        if rear_recheck == 0:
                            decisions.append("rear_bearing_unresolved")
                            break
                        continue
                if not near and (marker.y >= .60 or metres is not None and metres <= 10):
                    for hold in holds.values():
                        await hold.stop()
                    near = True
                    active_side = None
                    decisions.append("near_stop_for_fresh_frame")
                    await asyncio.sleep(min(.20, max(0, deadline - time.monotonic())))
                    continue
                threshold = 0.05 if active_side else 0.085
                side = ("d" if offset > 0 else "a") if abs(offset) > threshold else None
                keys = [near_direction(marker, side, last_step)] if near else ["w"]
                if not near and side:
                    keys.append(side)
                if align_camera:
                    keys = ["w"]
                if near and keys == ["s"] and last_step == "s" and marker.y >= .78 and side:
                    # A pinned rear marker can keep nearly the same screen x
                    # while walking straight back. Correct toward its side too.
                    keys.append(side)
                if (error_code == "treasure_unreachable" and not rear_turn_used
                        and keys[0] == "s" and marker.y >= .84 and metres is None):
                    if (rear_anchor is None or abs(marker.x - rear_anchor.x) > .025
                            or abs(marker.y - rear_anchor.y) > .015):
                        rear_anchor, rear_steps = marker, 0
                    if rear_steps >= 3:
                        # A clamped arrow shows bearing but cannot measure range.
                        # Change bearing once, with movement released, then reobserve.
                        for hold in holds.values():
                            await hold.stop()
                        await turn(game, 120 if marker.x >= .5 else -120)
                        decisions.append("rear_marker_change_view")
                        rear_turn_used = True
                        rear_recheck = 2
                        if distance_task is not None:
                            distance_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await distance_task
                            distance_task = None
                        metres = distance_at = None
                        distance_due = 0.0
                        active_side = last_step = None
                        continue
                    rear_steps += 1
                else:
                    rear_anchor, rear_steps = None, 0
                decided = time.monotonic()
                if decided >= deadline:
                    break
                lease = min(movement_lease(metres, marker), deadline - decided)
                if near:
                    # At interaction range one step gets one observation. A
                    # delayed capture or OCR cannot renew an in-flight step.
                    lease = min(lease, .16 if metres is not None and metres <= 4 else .22)
                elif decided - capture_started >= .85:
                    lease = min(lease, .45)
                starts_moving = any(not holds[key].held for key in keys)
                for key, hold in holds.items():
                    if key not in keys:
                        await hold.stop()
                for key in keys:
                    # Keep forward motion continuous, but stop the lateral correction
                    # sooner so camera and stream delay cannot overshoot the target.
                    correction = max(.22, min(.7, abs(offset) * (metres or 8) / 3.5))
                    await holds[key].renew(min(lease, correction) if key != "w" else lease)
                active_side = side
                travelled = True
                sent = time.monotonic()
                latency.record_cycle(t_frame=capture_started, t_detect=detected, t_decide=decided,
                                     t_input_sent=sent, frame_ms=(arrived-capture_started)*1000,
                                     expect_effect=starts_moving)
                observations.append({
                    "x": round(marker.x, 3), "y": round(marker.y, 3),
                    "metres": metres, "keys": keys, "lease": round(lease, 3), "near": near,
                    "frame": round(arrived-started, 3), "detected": round(detected-started, 3),
                    "input": round(sent-started, 3),
                })
                if near:
                    await asyncio.sleep(min(lease, max(0, deadline - time.monotonic())))
                    for key in keys:
                        await holds[key].stop()
                    last_step = keys[0]
                    near_step_pending = True
                    await asyncio.sleep(min(.20, max(0, deadline - time.monotonic())))
            if travelled:
                for hold in holds.values():
                    await hold.stop()
                await game.frame(fresh=True)
                if hit := await read():
                    if not confirm_twice:
                        return hit
                    confirmed = await confirm_prompt(game, lambda _: read())
                    if confirmed and confirmed.text == hit.text:
                        return confirmed
    finally:
        if distance_task is not None:
            distance_task.cancel()
            with suppress(asyncio.CancelledError):
                await distance_task
        game.treasure_navigation_performance = {
            "elapsed_seconds": round(time.monotonic()-started, 2),
            "interaction_checks": interaction_checks,
            "interaction_ocr_ms": round(interaction_ms, 1),
            "stage_latency_ms": latency.summary(),
            "decisions": decisions,
            "waypoints": observations,
            **({key: getattr(tracker, key) for key in (
                "local_searches", "global_searches", "tracked_frames",
                "distance_checks", "distance_ms", "shape_ms",
            )} if tracker else {}),
        }

    await game.capture_evidence(error_code)
    raise TaskError(error_code, "未在时限内确认当前目标的领奖交互",
                    details={"performance": game.treasure_navigation_performance})


async def approach_treasure(game, *, timeout=60):
    tracker = TreasureTracker()

    async def locate(frame):
        markers = await observed_waypoints(game, WAYPOINT_REGION, tracker, frame=frame)
        return max(markers, key=lambda marker: marker.score, default=None)

    return await approach_marker(game, locate, instance_prompt, timeout=timeout,
                                 error_code="treasure_unreachable", tracker=tracker)
