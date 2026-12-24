"""Approach a visible reward with continuous, distance-aware WASD movement."""

import asyncio
import math
import time
from contextlib import AsyncExitStack, suppress

import cv2
import numpy as np

from cloud_nte.game.common.latency import StageLatencyTracker
from cloud_nte.game.common.minimap import MINIMAP_BOTTOM, MINIMAP_RIGHT
from cloud_nte.game.common.movement import DirectionHold, _motion_sample
from cloud_nte.game.common.targets import turn
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.stamina.reward_trace import remember
from cloud_nte.game.modules.stamina.treasure import (
    TreasureTracker,
    interaction_key_visible,
    observed_waypoints,
    prompt_visible,
    waypoint_distance,
)
from cloud_nte.runtime.browser import TaskError

REWARD_PROMPTS = ("领取", "收取", "谢礼")
PROMPT_REGION = (0.58, 0.38, 0.28, 0.30)
WAYPOINT_REGION = (0.09, 0.10, 0.82, 0.81)
REVERSE_DIRECTION = {"w": "s", "s": "w", "a": "d", "d": "a"}


def movement_lease(metres, marker, *, near_y=.60, default_lease=.9):
    """The lease bounds unobserved movement; renewing it does not resend keyDown."""
    limit = .4 if marker.y >= near_y + .02 else max(1.2, default_lease)
    if metres is None:
        return min(limit, default_lease)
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
    white &= ((crop.max(axis=2) - crop.min(axis=2)) <= 32).astype(np.uint8) * 255
    for contour in cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if not 22 * scale**2 <= cv2.contourArea(contour) <= 85 * scale**2:
            continue
        _, _, w, h = cv2.boundingRect(contour)
        if max(w, h) > 16 * scale:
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
    return await game.find(list(REWARD_PROMPTS), PROMPT_REGION, contains=True, score=0.85)


async def confirm_prompt(game, read_prompt=instance_prompt):
    """Read again after releasing movement; the interaction range can be transient."""
    previous = getattr(game, "last_video", None)
    for _ in range(3):
        await game.frame(fresh=True)
        current = getattr(game, "last_video", None)
        if previous is None or current is None or all(a > b for a, b in zip(current, previous)):
            return await read_prompt(game)
    return None


async def reverse_reward_step(game, keys, duration):
    """Reverse the last camera-relative leg, releasing both axes before returning."""
    reverse = [REVERSE_DIRECTION[key] for key in keys]
    if not reverse:
        return
    if len(reverse) == 1 and hasattr(game.browser.input, "hold"):
        await game.browser.input.hold(reverse[0], duration)
    else:
        async with AsyncExitStack() as stack:
            for key in reverse:
                hold = await stack.enter_async_context(DirectionHold(game.browser.input, key))
                await hold.renew(duration)
            await asyncio.sleep(duration)
    await asyncio.sleep(.20)


async def retry_reward_position(game):
    motion = getattr(game, "treasure_navigation_performance", None) or {}
    keys = motion.get("last_movement_keys")
    if keys is None and motion.get("waypoints"):
        keys = motion["waypoints"][-1].get("keys")
    if keys:
        await game.checkpoint()
        await reverse_reward_step(game, keys, .16)
        if hasattr(getattr(game, "ctx", None), "log"):
            game.ctx.log(f"领奖位置微调：沿来路反向短按 {'+'.join(REVERSE_DIRECTION[k].upper() for k in keys)} 0.16 秒")
        if getattr(game, "reward_trace", None) is not None:
            remember(game, "adjusted", await game.frame(fresh=True))


async def open_domain_reward(game, interaction, read_prompt, settle):
    prompt = interaction
    title_region = (.30, .28, .40, .14)
    for attempt in range(2):
        if not attempt:
            remember(game, "before_f")
        await game.press("f", settle=settle)
        try:
            await game.wait_text("领取奖励", title_region, timeout=3)
            return
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
        frame = await game.frame(fresh=True)
        remember(game, "after_f", frame)
        if await game.find("领取奖励", title_region) or await game.find("本性像素", (.2, .4, .6, .2), contains=True):
            return
        prompt = await read_prompt(game)
        if ((prompt and normalized_text(prompt.text) != normalized_text(interaction.text))
                or not await game.find(["挑战成功", "挑战完成"], (.33, .15, .34, .14), score=.9)):
            # Let the caller observe a slow panel transition without moving.
            return
        if attempt or not prompt:
            raise TaskError("reward_prompt_lost", "界域已清场，F 未打开领奖面板，重新核对领奖位置")


async def open_reward_panel(game, interaction, *, read_prompt=instance_prompt, settle=0.4,
                              allowed=None, retry_domain_prompt=False, retry_drop_visible=None):
    await game.browser.input.release()
    confirmed = interaction
    if not any(word in normalized_text(interaction.text) for word in REWARD_PROMPTS):
        # Other interactions (e.g. containment) may submit directly.
        if not allowed or normalized_text(interaction.text) not in allowed:
            raise TaskError("reward_interaction_unverified", "未确认领奖交互，未发送 F")
        confirmed = await confirm_prompt(game, read_prompt)
        if not confirmed:
            await asyncio.sleep(.2)
            confirmed = await confirm_prompt(game, read_prompt)
        if not confirmed or normalized_text(confirmed.text) != normalized_text(interaction.text):
            raise TaskError("reward_prompt_lost", "松键后交互已消失，未发送 F")
    if retry_domain_prompt:
        return await open_domain_reward(game, confirmed, read_prompt, settle)
    remember(game, "before_f")
    await game.press("f", settle=settle)
    if not retry_drop_visible:
        return
    title_region = (.30, .28, .40, .14)
    try:
        await game.wait_text("领取奖励", title_region, timeout=2)
        return
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
    # Retry only the identified F-to-open prompt, on a still-cleared arena.
    # Check all evidence on the same fresh frame immediately before the input.
    frame = await game.frame(fresh=True)
    remember(game, "after_f", frame)
    if await game.find("领取奖励", title_region) or await game.find(
        "本性像素", (.2, .4, .6, .2), contains=True
    ):
        return
    if not await asyncio.to_thread(retry_drop_visible, frame):
        return
    prompt = await read_prompt(game)
    if prompt and normalized_text(prompt.text) == normalized_text(confirmed.text):
        await game.press("f", settle=settle)


async def _rotate_step_center(
    game,
    controls,
    *,
    key: str = "a",
    hold_seconds: float = 0.08,
    pre_center_sleep: float = 0.22,
    settle: float = 0.25,
) -> bool:
    """Turn character briefly via WASD, then center camera behind them with middle click.

    Avoids cloud relative-mouse deadzones in cleared reward arenas (no enemies alive).
    """
    if not hasattr(game, "tap"):
        return False
    if hasattr(controls, "hold"):
        await controls.hold(key, hold_seconds)
    elif hasattr(controls, "key_down") and hasattr(controls, "key_up"):
        await controls.key_down(key)
        try:
            await asyncio.sleep(hold_seconds)
        finally:
            await controls.key_up(key)
    else:
        return False
    if pre_center_sleep > 0:
        await asyncio.sleep(pre_center_sleep)
    await game.tap(0.5, 0.5, button="middle", settle=settle)
    return True


def _is_marker_near(marker, metres, *, near_y: float, near_bottom_y: float | None = None) -> bool:
    if metres is not None and metres <= 5:
        return True
    if marker.y >= near_y:
        return True
    if near_bottom_y is not None:
        return (marker.y + getattr(marker, "height", 0.0) * 0.5) >= near_bottom_y
    return False


async def move_camera_trusted(game, horizontal: float, vertical: float) -> bool:
    page = getattr(getattr(game, "browser", None), "page", None)
    ctl = getattr(getattr(game, "browser", None), "input", None)
    if page is None or ctl is None or not hasattr(page, "locator"):
        return False
    bounds = await page.locator("#gameVideo video").bounding_box()
    if not bounds:
        return False
    x = bounds["x"] + bounds["width"] * 0.5
    y = bounds["y"] + bounds["height"] * 0.48
    await ctl.key_down("Alt")
    try:
        await asyncio.sleep(0.08)
        await page.mouse.move(x, y)
    finally:
        await ctl.key_up("Alt")
    await asyncio.sleep(0.08)
    await page.mouse.move(x + horizontal * bounds["width"], y + vertical * bounds["height"], steps=2)
    await asyncio.sleep(0.15)
    return True


async def _align_camera_trusted(game, offset: float, *, max_fraction=None, gain=.22) -> bool:
    direction = 1 if offset > 0 else -1
    fraction = float(np.clip(abs(offset) * gain, .025 if gain > .22 else .045, .15 if gain > .22 else .11))
    if max_fraction is not None:
        fraction = min(fraction, max_fraction)
    return await move_camera_trusted(game, direction * fraction, 0)


def _arena_features(pixels):
    # Match scenery across camera turns. Exclude the party, minimap,
    # challenge banner and the character moving in place.
    small = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    band = cv2.cvtColor(small[50:153, 65:420], cv2.COLOR_BGR2GRAY)
    mask = np.full(band.shape, 255, dtype=np.uint8)
    map_bottom = max(0, math.ceil(MINIMAP_BOTTOM * 270) - 50)
    map_right = max(0, math.ceil(MINIMAP_RIGHT * 480) - 65)
    mask[:map_bottom, :map_right] = 0
    mask[:24, 95:255] = 0
    mask[40:, 131:217] = 0
    return cv2.ORB_create(nfeatures=500, fastThreshold=10).detectAndCompute(band, mask)


def _arena_shift(before, after):
    points, descriptors = before
    following, candidates = after
    if descriptors is None or candidates is None or len(candidates) < 2:
        return None
    offsets = []
    for best, second in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(descriptors, candidates, k=2):
        x, y = points[best.queryIdx].pt
        nx, ny = following[best.trainIdx].pt
        if best.distance < .78 * second.distance and abs(ny-y) < 12:
            offsets.append(nx-x)
    if len(offsets) < 7:
        return None
    median = np.median(offsets)
    agreeing = [dx for dx in offsets if abs(dx-median) < 10]
    if len(agreeing) >= max(7, .58 * len(offsets)):
        return float(np.median(agreeing))
    return None


async def approach_marker(game, locate, read_prompt, *, timeout, error_code, tracker=None,
                          confirm_twice=False, align_camera=False, sweep_when_lost=False,
                          short_sweep=False, align_offcenter=False, prefer_keyboard_rotate=False,
                          near_y=.60, near_bottom_y=None, near_lease=.22,
                          default_lease=.9, search_timeout=None, check_scene=None, fine_turn_fraction=None,
                          shoulder_offset=0.0, reward_sweep=False, tracked_bearing_turn=False,
                          reposition_from_edge=None, reward_turn_dwell=0.0, retry_reward_sweep=False):
    started = time.monotonic()
    search_deadline = started + (search_timeout if search_timeout is not None else timeout)
    hard_deadline = started + (
        search_timeout + timeout if search_timeout is not None else timeout
    )
    deadline = search_deadline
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
    approach_keys = ()
    backtrack_keys = ()
    lost_label = None
    reverse_steps = 0
    rear_anchor = None
    rear_steps = 0
    rear_turn_used = False
    rear_reads_left = None
    camera_search = None
    previous_view = None
    unconfirmed_turns = 0
    sweep_trusted = short_sweep
    reposition_walks = 0
    offcenter_aligns = 0
    edge_turns = 0
    use_keyboard_rotate = prefer_keyboard_rotate
    keyboard_rotate_attempts = 0
    shoulder = None
    last_offset = None
    last_alignment = reversals = 0
    prompt_interval = 7.0 if reward_sweep else 3.5 if (short_sweep or sweep_when_lost) else 1.5
    sweep_limit = 36 if short_sweep or tracker is not None else 18
    check_after_turn = False
    turn_dwells = 0
    turn_dwell_credit = 0.0
    wide_reward_sweep = False
    wide_sweep_direction = None
    reward_round_turns = 0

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

    async def backtrack(holds):
        nonlocal reverse_steps, prompt_due, backtrack_keys
        if not approach_keys or reverse_steps >= 2:
            return False
        for hold in holds.values():
            await hold.stop()
        duration = min((.16, .22)[reverse_steps], deadline - time.monotonic())
        if duration < .05:
            return False
        keys = [REVERSE_DIRECTION[key] for key in approach_keys]
        reverse_steps += 1
        decisions.append("lost_near_reverse:" + "+".join(keys))
        if hasattr(getattr(game, "ctx", None), "log"):
            game.ctx.log(f"领奖位置已错过，沿来路短退 {duration:.2f} 秒，再核对交互")
        await reverse_reward_step(game, approach_keys, duration)
        backtrack_keys = tuple(keys)
        prompt_due = 0.0
        return True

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
                remember(game, "start", frame)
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
                    approach_keys, lost_label = (), None
                    continue
                if moving:
                    approach_keys = tuple(k for k in approach_keys if holds[k].held)
                elif len(approach_keys) > 1:
                    # Both keys may have been released during capture. A short
                    # strafe that ended before W is no longer part of the last leg.
                    end = max(holds[k].released_at for k in approach_keys)
                    approach_keys = tuple(k for k in approach_keys if end - holds[k].released_at < .06)
                has_bubble = interaction_key_visible(frame) or prompt_visible(frame)
                if (
                    has_bubble
                    or lost_label is not None
                    or near_step_pending
                    or (not moving and arrived >= prompt_due
                        and (near or not (short_sweep and reward_sweep) or searches or misses))
                ):
                    if has_bubble:
                        for hold in holds.values():
                            await hold.stop()
                        decisions.append("prompt_stop")
                    hit = await read()
                    prompt_due = time.monotonic() + prompt_interval
                    if hit and (lost_label is None or hit.text == lost_label):
                        for hold in holds.values():
                            await hold.stop()
                        if not confirm_twice:
                            return hit
                        if approach_keys:
                            # Let the stream catch up with key-up before handing off to F.
                            await asyncio.sleep(min(.15, max(0, deadline - time.monotonic())))
                        confirmed = await confirm_prompt(game, lambda _: read())
                        if confirmed and confirmed.text == hit.text:
                            return confirmed
                        lost_label = hit.text
                        # The confirmation advances the video. Recheck the scene on
                        # the next fresh frame before issuing any corrective movement.
                        continue
                    if lost_label is not None:
                        if await backtrack(holds):
                            continue
                        lost_label = None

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
                if marker:
                    remember(game, "target", frame)
                detected = time.monotonic()
                if detected >= deadline:
                    break
                if check_after_turn:
                    check_after_turn = False
                    if marker is None:
                        dwell = reward_turn_dwell + (.20 if wide_reward_sweep else 0)
                        if not turn_dwells:
                            game.ctx.log(f"转镜后暂未确认炭团，同一朝向至少留 {dwell:.2f} 秒复看")
                        turn_dwells += 1
                        decisions.append("recheck_after_reward_turn")
                        # Recognition of the first image already consumes some of
                        # the settling time. Keep the interval between fresh images.
                        elapsed = min(dwell, detected - arrived)
                        turn_dwell_credit += elapsed
                        await asyncio.sleep(min(dwell - elapsed, max(0, deadline - detected)))
                        continue
                if marker and getattr(locate, "turn_only", False) is True:
                    for hold in holds.values():
                        await hold.stop()
                    offset = marker.x - .5
                    if edge_turns < 2 and await _align_camera_trusted(game, offset, gain=.39):
                        decisions.append(f"align_edge_drop:{offset:+.3f}")
                        edge_turns += 1
                        camera_search = None
                        misses = 0
                        last_offset = offset
                        approach_keys = ()
                        check_after_turn = reward_turn_dwell > 0
                        continue
                    marker = None
                if rear_reads_left is not None:
                    # A marker pinned to the bottom only gives a rear bearing. Wait
                    # for fresh views with movement released, then use the normal
                    # camera search until a usable marker or the actual prompt returns.
                    measured = tracker is not None and tracker.distance_frame is frame and tracker.metres is not None
                    if marker and (marker.y < .78 or measured):
                        rear_reads_left = None
                        near = marker.y >= near_y or (measured and tracker.metres <= 5)
                    else:
                        if rear_reads_left:
                            rear_reads_left -= 1
                            if rear_reads_left:
                                continue
                            decisions.append("rear_bearing_unresolved")
                            if not sweep_when_lost:
                                break
                            prompt_due = 0.
                        marker = None
                if not marker:
                    if (
                        short_sweep
                        and moving
                        and not near and not shoulder_offset
                        and misses == 0
                        and not getattr(locate, "pending", False)
                    ):
                        # Tolerate a single occluded/flickered detection while walking
                        # instead of slamming the brakes mid-stride.
                        misses += 1
                        decisions.append("transient_miss_hold")
                        continue
                    if align_camera or sweep_when_lost:
                        for hold in holds.values():
                            await hold.stop()
                        if getattr(locate, "pending", False):
                            decisions.append("verify_drop_candidate")
                            continue
                    rear_anchor = None
                    rear_steps = 0
                    misses += 1
                    if near and misses >= 2 and await backtrack(holds):
                        continue
                    if shoulder_offset and last_offset is not None and misses <= 3:
                        # Stop and recheck an occlusion locally before searching around the arena.
                        if misses == 2 and shoulder:
                            correction = last_offset - shoulder * shoulder_offset
                            if abs(correction) > .035:
                                if await _align_camera_trusted(game, correction, max_fraction=fine_turn_fraction):
                                    approach_keys = ()
                        decisions.append("recheck_last_drop")
                        continue
                    if misses < 2:
                        continue
                    for hold in holds.values():
                        await hold.stop()
                    active_side = None
                    metres = None
                    if not short_sweep and misses < 3:
                        continue
                    # WASD is camera-relative. Never undo an old vector after a turn.
                    approach_keys = ()
                    if (align_camera or sweep_when_lost) and hasattr(frame, "pixels"):
                        if reposition_from_edge and not travelled and deadline - time.monotonic() >= 3:
                            direction = await reposition_from_edge(frame)
                            if direction:
                                decisions.append(f"search_reposition_on_visible_floor:{direction}")
                                camera_search = None
                                misses = 0
                                travelled = True
                                continue
                        from cloud_nte.game.modules.overworld.overworld_field import (
                            CameraSweep,
                            minimap,
                        )

                        mini = minimap(cv2.resize(frame.pixels, (1920, 1080)))
                        remember(game, "search", frame)
                        if camera_search is None:
                            direction = 1 if short_sweep else search_direction
                            if shoulder_offset and last_offset is not None:
                                direction = 1 if last_offset > 0 else -1
                            if wide_reward_sweep:
                                direction = wide_sweep_direction
                            camera_search = CameraSweep(
                                mini, direction
                            )
                            camera_search.trusted = sweep_trusted
                            if tracker is not None or reward_sweep:
                                previous_view = _arena_features(frame.pixels)
                                unconfirmed_turns = 0
                        else:
                            delta = camera_search.observe(mini)
                            if tracker is not None or reward_sweep:
                                view = _arena_features(frame.pixels)
                                shift = _arena_shift(previous_view, view)
                                previous_view = view
                                if shift is None:
                                    confirmed = delta is not None and delta >= 4
                                else:
                                    confirmed = -shift * camera_search.direction >= 8
                                unconfirmed_turns = 0 if confirmed else unconfirmed_turns + 1
                                decisions.append("treasure_scene_shift:" + ("unknown" if shift is None else f"{shift:.0f}px"))
                                if (reward_sweep and reward_round_turns < CameraSweep.REWARD_WIDE_STEP_LIMIT
                                        and unconfirmed_turns >= 2 and shift is not None
                                        and abs(shift) < 4 and (delta is None or abs(delta) < 4)):
                                    if await _rotate_step_center(game, controls, key="d" if camera_search.direction > 0 else "a"):
                                        unconfirmed_turns = 0
                                        camera_search.attempts += 1
                                        reward_round_turns += 1
                                        decisions.append("reward_turn_recenter")
                                        game.ctx.log("连续转镜后场景仍未移动，已短步侧转并回正镜头")
                                        continue
                                if unconfirmed_turns >= 2 and not camera_search.trusted:
                                    camera_search.trusted = True
                                    decisions.append("treasure_turn_unconfirmed_use_mouse")
                        max_attempts = 12 if use_keyboard_rotate else sweep_limit
                        if reward_sweep:
                            max_attempts = (CameraSweep.REWARD_WIDE_STEP_LIMIT if wide_reward_sweep
                                            else CameraSweep.REWARD_STEP_LIMIT)
                        used_turns = reward_round_turns if reward_sweep and retry_reward_sweep else camera_search.attempts
                        if camera_search.complete or used_turns >= max_attempts:
                            if reward_sweep and retry_reward_sweep and not wide_reward_sweep:
                                wide_reward_sweep = True
                                wide_sweep_direction = -camera_search.direction
                                locate.wide_scan = True
                                camera_search = None
                                misses = 0
                                reward_round_turns = 0
                                decisions.append("search_drop_second_round")
                                game.ctx.log("首圈未确认炭团，反向扩大搜索步幅并延长停镜复核")
                                continue
                            if short_sweep and not reward_sweep and reposition_walks < 2:
                                reposition_walks += 1
                                decisions.append(f"search_reposition_walk:{reposition_walks}")
                                camera_search = None
                                keyboard_rotate_attempts = 0
                                use_keyboard_rotate = prefer_keyboard_rotate
                                misses = 0
                                walk_end = min(deadline, time.monotonic() + 2.0)
                                await holds["w"].renew(max(0.1, walk_end - time.monotonic()))
                                travelled = True
                                while time.monotonic() < walk_end:
                                    await asyncio.sleep(
                                        min(0.45, max(0.0, walk_end - time.monotonic()))
                                    )
                                    f = await game.frame(fresh=True)
                                    if interaction_key_visible(f) or prompt_visible(f):
                                        await holds["w"].stop()
                                        hit = await read()
                                        if hit:
                                            if not confirm_twice:
                                                return hit
                                            confirmed = await confirm_prompt(game, lambda _: read())
                                            if confirmed and confirmed.text == hit.text:
                                                return confirmed
                                        break
                                await holds["w"].stop()
                                await asyncio.sleep(min(0.12, max(0.0, deadline - time.monotonic())))
                                continue
                            decisions.append("full_drop_search_exhausted" if camera_search.complete
                                             else "camera_turn_limit_reached")
                            break
                        if use_keyboard_rotate:
                            if keyboard_rotate_attempts >= 2 and getattr(camera_search, "stalled", 0) >= 2:
                                use_keyboard_rotate = False
                                decisions.append("keyboard_rotate_fallback_mouse")
                            else:
                                rotated = await _rotate_step_center(
                                    game,
                                    controls,
                                    key="a",
                                    hold_seconds=0.08,
                                    pre_center_sleep=0.22,
                                    settle=0.25,
                                )
                                if rotated:
                                    camera_search.attempts += 1
                                    keyboard_rotate_attempts += 1
                                    decisions.append(
                                        f"search_drop_key_turn:{camera_search.attempts}:{camera_search.degrees:.0f}deg"
                                    )
                                    continue
                                use_keyboard_rotate = False
                        # Search once per new heading. Alignment uses the smaller
                        # corrections above and below this branch.
                        if reward_sweep:
                            degrees = (CameraSweep.REWARD_WIDE_STEP_DEGREES if wide_reward_sweep
                                       else CameraSweep.REWARD_STEP_DEGREES)
                            if wide_reward_sweep:
                                await camera_search.reward_step(game, degrees=degrees)
                            else:
                                await camera_search.reward_step(game)
                            reward_round_turns += 1
                            sweep_label = "第二圈寻找奖励" if wide_reward_sweep else "寻找奖励"
                            attempt = reward_round_turns if retry_reward_sweep else camera_search.attempts
                            game.ctx.log(f"{sweep_label}：第 {attempt}/{max_attempts} 次转镜，目标 {degrees}°")
                            check_after_turn = reward_turn_dwell > 0
                        elif fine_turn_fraction:
                            await camera_search.step(game, short=True, mouse_fraction=fine_turn_fraction)
                        else:
                            await camera_search.step(game, short=short_sweep or tracker is not None)
                        sweep_trusted = camera_search.trusted
                        used_turns = reward_round_turns if reward_sweep and retry_reward_sweep else camera_search.attempts
                        decisions.append(f"search_drop_turn:{used_turns}:{camera_search.degrees:.0f}deg")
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
                keyboard_rotate_attempts = 0
                use_keyboard_rotate = prefer_keyboard_rotate
                if search_timeout is not None:
                    deadline = max(deadline, min(hard_deadline, detected + max(timeout, 45)))
                offset = marker.x - 0.5
                last_offset = offset
                if shoulder_offset and (shoulder is None or offset * shoulder < -.10):
                    shoulder = 1 if offset >= 0 else -1
                camera_error = offset - (shoulder or 0) * shoulder_offset
                pointer = drop_pointer(frame, marker) if align_camera else None
                align_tolerance = .08 if any(hold.held for hold in holds.values()) else .045
                verified_front = (align_camera and pointer is None
                                  and getattr(locate, "verified_bearing", False) is True)
                if verified_front:
                    align_tolerance = .115
                short_step = False
                if align_camera and (pointer is not None or abs(camera_error) > align_tolerance):
                    for hold in holds.values():
                        await hold.stop()
                    if pointer is None:
                        search_direction = 1 if camera_error > 0 else -1
                    elif abs(offset) > align_tolerance:
                        search_direction = 1 if offset > 0 else -1
                    elif abs(pointer) > 4:
                        search_direction = 1 if pointer > 0 else -1
                    approach_keys = ()
                    active_side = None
                    if tracked_bearing_turn:
                        # Never walk on a rear pointer. If it flips across the
                        # centre, finish turning in one direction until it clears.
                        if reversals < 3 or pointer is None:
                            reversals = reversals + 1 if last_alignment == -search_direction else 0
                        if reversals >= 3 and pointer is not None:
                            search_direction = last_alignment
                        last_alignment = search_direction
                        short_step = reversals >= 3 and pointer is None
                        if short_step:
                            decisions.append("break_alignment_oscillation")
                        else:
                            bearing = camera_error if pointer is None else search_direction * max(.16, abs(offset))
                            if not await _align_camera_trusted(game, bearing, max_fraction=.15, gain=.39):
                                decisions.append("trusted_camera_unavailable")
                                break
                            decisions.append(f"align_drop_trusted:{bearing:+.3f}")
                            continue
                    else:
                        dx = search_direction * (120 if pointer is not None else
                                                 int(np.clip(abs(camera_error) * 450, 16, 120)))
                        await turn(game, dx)
                        decisions.append(f"align_drop:{dx}")
                        continue
                if not short_sweep and abs(offset) >= 0.08:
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
                if near and marker.y < near_y - .05 and (metres is None or metres > 7):
                    if near_bottom_y is None or (marker.y + getattr(marker, "height", 0.0) * 0.5) < near_bottom_y - .05:
                        near = False
                        decisions.append("near_reset_far_marker")
                if not near and _is_marker_near(
                    marker, metres, near_y=near_y, near_bottom_y=near_bottom_y
                ):
                    for hold in holds.values():
                        await hold.stop()
                    near = True
                    prompt_due = 0.0
                    active_side = None
                    decisions.append("near_stop_for_fresh_frame")
                    await asyncio.sleep(min(.08, max(0, deadline - time.monotonic())))
                    continue
                if (
                    align_offcenter
                    and not align_camera
                    and not near
                    and abs(camera_error) > (.045 if shoulder_offset else .14)
                    and offcenter_aligns < 2
                ):
                    for hold in holds.values():
                        await hold.stop()
                    aligned = False
                    if prefer_keyboard_rotate:
                        turn_key = "d" if offset > 0 else "a"
                        turn_secs = float(np.clip(abs(offset) * 0.35, 0.07, 0.16))
                        aligned = await _rotate_step_center(
                            game,
                            controls,
                            key=turn_key,
                            hold_seconds=turn_secs,
                            pre_center_sleep=0.18,
                            settle=0.22,
                        )
                        if aligned:
                            approach_keys = ()
                            offcenter_aligns += 1
                            active_side = None
                            decisions.append(f"align_offcenter_key:{turn_key}:{offset:+.3f}")
                            continue
                    fraction = fine_turn_fraction
                    if tracked_bearing_turn and shoulder_offset:
                        # Keep the confirmed drop to one side of the avatar.
                        # Large errors take a larger step, with a fresh read after it.
                        fraction = max(fraction or 0, min(.10, abs(camera_error) * .29))
                    if not aligned and await _align_camera_trusted(game, camera_error, max_fraction=fraction):
                        approach_keys = ()
                        offcenter_aligns += 1
                        active_side = None
                        decisions.append(f"align_offcenter:{offset:+.3f}")
                        continue
                if abs(camera_error) <= (.045 if shoulder_offset else .14):
                    offcenter_aligns = 0
                threshold = 0.05 if active_side else 0.085
                side = ("d" if offset > 0 else "a") if abs(offset) > threshold else None
                keys = [near_direction(marker, side, last_step)] if near else ["w"]
                if not near and side and (not align_offcenter or abs(offset) > 0.08):
                    keys.append(side)
                if short_step:
                    keys = [side] if side and abs(offset) > .30 else ["w"]
                elif align_camera and (not verified_front or near):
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
                        approach_keys = ()
                        decisions.append("rear_marker_change_view")
                        rear_turn_used = True
                        rear_reads_left = 6 if sweep_when_lost else 2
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
                lease = min(
                    movement_lease(metres, marker, near_y=near_y, default_lease=default_lease),
                    deadline - decided,
                )
                if near:
                    # At interaction range one step gets one observation. A
                    # delayed capture or OCR cannot renew an in-flight step.
                    lease = min(lease, .16 if metres is not None and metres <= 4 else near_lease)
                elif decided - capture_started >= .85:
                    lease = min(lease, max(.45, default_lease * .85))
                last_alignment = reversals = 0
                if short_step:
                    lease = min(lease, .16)
                starts_moving = any(not holds[key].held for key in keys)
                for key, hold in holds.items():
                    if key not in keys:
                        await hold.stop()
                for key in keys:
                    # Keep forward motion continuous, but stop the lateral correction
                    # sooner so camera and stream delay cannot overshoot the target.
                    correction = max(.22, min(.7, abs(offset) * (metres or 8) / 3.5))
                    if shoulder_offset and not near and abs(offset) <= shoulder_offset + .06:
                        correction = min(correction, .12)
                    await holds[key].renew(min(lease, correction) if key != "w" else lease)
                approach_keys = tuple(keys)
                backtrack_keys = ()
                active_side = side
                travelled = True
                sent = time.monotonic()
                latency.record_cycle(t_frame=capture_started, t_detect=detected, t_decide=decided,
                                     t_input_sent=sent, frame_ms=(arrived-capture_started)*1000,
                                     expect_effect=starts_moving)
                observations.append({
                    "x": round(float(marker.x), 3), "y": round(float(marker.y), 3),
                    "metres": metres, "keys": keys, "lease": round(lease, 3), "near": near,
                    "frame": round(arrived-started, 3), "detected": round(detected-started, 3),
                    "input": round(sent-started, 3),
                })
                if near or short_step:
                    await asyncio.sleep(min(lease, max(0, deadline - time.monotonic())))
                    for key in keys:
                        await holds[key].stop()
                    last_step = keys[0]
                    near_step_pending = near
                    await asyncio.sleep(min(.08, max(0, deadline - time.monotonic())))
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
            **({"reward_turn_rechecks": turn_dwells, "reward_turn_dwell_credit_seconds": round(turn_dwell_credit, 2)}
               if reward_turn_dwell else {}),
            "last_movement_keys": list(backtrack_keys or approach_keys) if approach_keys else [],
            **({key: getattr(tracker, key) for key in (
                "local_searches", "global_searches", "tracked_frames",
                "distance_checks", "distance_ms", "shape_ms",
            )} if tracker else {}),
        }

    await game.capture_evidence(error_code)
    raise TaskError(error_code, "未在时限内确认当前目标的领奖交互",
                    details={"performance": game.treasure_navigation_performance})


async def approach_treasure(game, *, timeout=120):
    tracker = TreasureTracker()

    async def locate(frame):
        markers = await observed_waypoints(game, WAYPOINT_REGION, tracker, frame=frame)
        return max(markers, key=lambda marker: marker.score, default=None)

    return await approach_marker(game, locate, instance_prompt, timeout=timeout,
                                 error_code="treasure_unreachable", tracker=tracker,
                                 sweep_when_lost=True, reward_sweep=True, confirm_twice=False)
