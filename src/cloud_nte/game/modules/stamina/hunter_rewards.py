"""World Boss drops: locate the observed waypoint before opening any claim dialog."""

import asyncio
import time
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.game.common.exit_dialog import EXIT_REGION
from cloud_nte.game.common.visual import TextHit, normalized_text
from cloud_nte.game.modules.stamina.reward_navigation import approach_marker, drop_pointer
from cloud_nte.game.modules.stamina.treasure import reward_gray
from cloud_nte.runtime.browser import TaskError

INTERACTION = (0.58, 0.38, 0.28, 0.3)
HUNTER_RELAX_SECONDS = 8
HUNTER_REWARD_TURN_DWELL = .35


@lru_cache(maxsize=1)
def marker_template():
    template = cv2.imread(str(Path(__file__).parent / "assets" / "boss_treasure.png"), 0)
    if template is None:
        raise TaskError("resource_missing", "Boss 掉落识别素材缺失")
    return template


@lru_cache(maxsize=8)
def marker_variants(width):
    source = marker_template()
    face = cv2.imread(str(Path(__file__).parent / "assets" / "hunter_drop_face.png"), 0)
    scale = width / 1920
    variants = [
        cv2.GaussianBlur(cv2.resize(face, None, fx=scale * factor, fy=scale * factor), (3, 3), 0.5)
        for factor in (1, .85, .92, 1.08)
    ]
    # The distant Sea Prisoner marker has a 22x17 inner face at 1080p.
    variants.append(cv2.GaussianBlur(cv2.resize(face, (max(1, round(22 * scale)),
                                                       max(1, round(17 * scale)))), (3, 3), .5))
    distant = cv2.imread(str(Path(__file__).parent / "assets" / "hunter_drop_distant_face.png"), 0)
    variants.append(cv2.GaussianBlur(cv2.resize(distant, None, fx=scale, fy=scale), (3, 3), .5))
    near = cv2.imread(str(Path(__file__).parent / "assets" / "hunter_drop_near_face.png"), 0)
    variants.append(cv2.GaussianBlur(cv2.resize(near, None, fx=scale, fy=scale), (3, 3), .5))
    side = cv2.imread(str(Path(__file__).parent / "assets" / "hunter_drop_side_face.png"), 0)
    side = cv2.GaussianBlur(cv2.resize(side, None, fx=scale, fy=scale), (3, 3), .5)
    variants.extend((side, cv2.resize(side, None, fx=.8, fy=.8)))
    for glyph in (source, source[3:24, 1:19]):
        for factor in (1, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15):
            scale = width / 1920 * factor
            template = cv2.resize(glyph, None, fx=scale, fy=scale)
            variants.append(cv2.GaussianBlur(template, (3, 3), 0.5))
    return variants


DROP_REGION = (.09, .10, .89, .82)
DROP_BANDS = ((.28, .72), (.09, .32), (.68, .89))


@lru_cache(maxsize=8)
def _coarse_faces(width):
    # Keep the distinct faces plus representative sizes of the whole and
    # cropped diamonds. Their neighbouring scales are tested at native size.
    variants = marker_variants(width)
    scale = 960 / width
    return [cv2.resize(variants[i], None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            for i in (1, 0, 4, 5, 7, 8, 17, 20, 21)]


def _drop_peaks(frame, region, bands, threshold):
    coarse = frame.width >= 1280
    small = reward_gray(frame, coarse=coarse)
    height, width = small.shape
    left, top, right, bottom = region
    x, y = round(left * width), round(top * height)
    area = small[y:round(bottom * height), x:round(right * width)]
    variants = _coarse_faces(frame.width) if coarse else marker_variants(frame.width)
    for template in variants:
        h, w = template.shape
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
        # Score once, then take independent maxima so a side prop cannot
        # suppress the distant drop in the middle of the screen.
        for i, (lo, hi) in enumerate(bands):
            start = round(lo * width) - x
            stop = round(hi * width) - x - w + 1
            _, score, _, (dx, dy) = cv2.minMaxLoc(scores[:, start:stop])
            if score >= threshold:
                yield i, (score, (x + start + dx + w / 2) / width, (y + dy + h / 2) / height)


def _native_drop(frame, region, threshold, peak=None):
    left, top = round(frame.width * region[0]), round(frame.height * region[1])
    right, bottom = round(frame.width * region[2]), round(frame.height * region[3])
    if peak:
        _, x, y = peak
        cx, cy = round(x * frame.width), round(y * frame.height)
        radius = round(40 * frame.width / 1920)
        left, top = max(left, cx - radius), max(top, cy - radius)
        right, bottom = min(right, cx + radius), min(bottom, cy + radius)
    area = reward_gray(frame)[top:bottom, left:right]
    best = None
    # Try the common video sizes first. A threshold-confirmed glyph is enough;
    # scanning every remaining scale for a slightly better score adds no state.
    # The full glyph works best at 720p. At some distances the diamond blends
    # into hair, while its inner face remains stable. Both use the same gate.
    for template in marker_variants(frame.width):
        h, w = template.shape
        if h > area.shape[0] or w > area.shape[1]:
            continue
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= threshold and (best is None or score > best.score):
            best = TextHit(
                "boss_treasure",
                score,
                (left + x + w / 2) / frame.width,
                (top + y + h / 2) / frame.height,
                w / frame.width,
                h / frame.height,
            )
            if threshold >= .85 or score >= .90:
                return best
    return best


def reward_waypoint(frame, *, threshold=.90, region=DROP_REGION):
    left, top, right, bottom = region
    if frame.width < 1280 or (right - left) * (bottom - top) <= .25:
        return _native_drop(frame, region, threshold)
    # Subpixel resampling can cost the smallest 15px face over .20 in
    # correlation. Coarse scores propose positions only, never a clear.
    for _, peak in _drop_peaks(frame, region, [(left, right)], max(.58, threshold - .24)):
        if hit := _native_drop(frame, region, threshold, peak):
            return hit
    return None


def reward_interaction(hits):
    return next(
        (
            h
            for h in hits
            if h.score >= 0.9
            and (
                normalized_text(h.text) in {"收容", "领取奖励", "收取奖励"}
                or normalized_text(h.text).endswith("的谢礼")
            )
            and 0.58 < h.x < 0.86
            and 0.38 < h.y < 0.68
        ),
        None,
    )


def drop_face_visible(frame, hit):
    """The drop has two bright, level eyes inside a single dark, ringed face."""
    scale = frame.width / 1920
    radius = round(24 * scale)
    x, y = round(hit.x * frame.width), round(hit.y * frame.height)
    crop = frame.pixels[y-radius:y+radius+1, x-radius:x+radius+1]
    if not crop.size:
        return False
    gray = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (49, 49))
    contours, tree = cv2.findContours(cv2.threshold(gray, 150, 255, cv2.THRESH_BINARY)[1],
                                      cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if tree is None:
        return False
    eyes = {}
    for i, contour in enumerate(contours):
        parent = tree[0, i, 3]
        if parent < 0 or tree[0, parent, 3] < 0:
            continue
        left, top, w, h = cv2.boundingRect(contour)
        cx, cy = left + w/2, top + h/2
        if not (2 <= w <= 6 and 2 <= h <= 7 and abs(cx-24) <= 10 and abs(cy-24) <= 7):
            continue
        _, _, fw, fh = cv2.boundingRect(contours[parent])
        if not (10 <= fw <= 26 and 8 <= fh <= 23):
            continue
        siblings = eyes.setdefault(parent, [])
        if any(3.5 <= abs(cx-ex) <= 10 and abs(cy-ey) <= 1.5 for ex, ey in siblings):
            return True
        siblings.append((cx, cy))
    return False


def _drop_region(hit, horizontal, vertical):
    return (max(DROP_REGION[0], hit.x - horizontal), max(DROP_REGION[1], hit.y - vertical),
            min(DROP_REGION[2], hit.x + horizontal), min(DROP_REGION[3], hit.y + vertical))


def _same_drop(hit, previous, *, horizontal=.025, vertical=.022):
    return abs(hit.x - previous.x) < horizontal and abs(hit.y - previous.y) < vertical


def _relaxed_drop_candidates(frame):
    # A bright prop near the edge can score higher than the actual distant
    # waypoint. Give each part of the frame its own candidate for verification.
    candidates = []
    peaks = [None] * len(DROP_BANDS)
    for i, peak in _drop_peaks(frame, DROP_REGION, DROP_BANDS, .58):
        if peaks[i] is None or peak[0] > peaks[i][0]:
            peaks[i] = peak
    for peak, (left, right) in zip(peaks, DROP_BANDS):
        if not peak:
            continue
        hit = _native_drop(frame, (left, DROP_REGION[1], right, DROP_REGION[3]), .70, peak)
        if hit and not any(_same_drop(hit, previous) for previous in candidates):
            candidates.append(hit)
    return candidates


async def _drop_evidence(game, frame, hit, *, previous_frame=None, previous_hit=None):
    from cloud_nte.game.modules.stamina.treasure import waypoint_distance

    if drop_face_visible(frame, hit):
        return "face_confirmed"
    metres = await waypoint_distance(game, frame, hit, enhance_small_text=True)
    if metres is None and previous_frame is not None:
        metres = await waypoint_distance(game, previous_frame, previous_hit, enhance_small_text=True)
    return "distance_confirmed" if metres is not None else None


async def verified_relaxed_drop(game, frame):
    """Find independent visual evidence for a reward before declaring a clear."""
    for hit in await asyncio.to_thread(_relaxed_drop_candidates, frame):
        if await _drop_evidence(game, frame, hit):
            return hit
    return None


async def approach_reward(game, *, timeout=None):
    from cloud_nte.game.common.targets import turn
    from cloud_nte.game.modules.stamina.hunter_combat import health_fill

    controls = getattr(getattr(game, "browser", None), "input", None)
    live_input = hasattr(controls, "key_down") and hasattr(controls, "key_up")
    if timeout is None:
        timeout = 100 if live_input else 30
    if live_input:
        misses = 0
        previous = None
        anchor = None
        # The observer may already have spent the strict search window in
        # this encounter. Carry time only, never a coordinate or authorization.
        now = time.monotonic()
        hint = getattr(game, "hunter_drop_hint", None)
        game.hunter_drop_hint = None
        relax_at = now if hint is not None and 0 <= now - hint <= 10 else now + 3.5
        verified = None
        weak_candidates = []
        weak_frame = None
        weak_frame_at = None
        fallback = {"searches": 0, "face_confirmed": 0, "distance_confirmed": 0, "tracked": 0}

        async def locate(frame):
            nonlocal misses, previous, anchor, verified, weak_candidates, weak_frame, weak_frame_at, relax_at
            locate.pending = False
            locate.verified_bearing = False
            if time.monotonic() < relax_at:
                candidate = None
                ref = previous or (anchor if misses <= 2 else None)
                if ref:
                    roi = _drop_region(ref, .12 if previous else .18, .10 if previous else .16)
                    candidate = await asyncio.to_thread(reward_waypoint, frame, threshold=.85, region=roi)
                if candidate is None:
                    candidate = await asyncio.to_thread(reward_waypoint, frame, threshold=.85 if misses else .90)
                if candidate and (candidate.score >= .90 or ref and _same_drop(
                    candidate, ref, horizontal=.035, vertical=.03,
                )):
                    edge = candidate.x < .18 or candidate.x > .82
                    if not edge or drop_face_visible(frame, candidate):
                        previous = anchor = candidate
                        misses = 0
                        return candidate
                    # An unverified edge match can keep steering away from a
                    # visible drop. Verify alternatives before moving the camera.
                    relax_at = time.monotonic()
                    fallback["unverified_edge"] = 1
                else:
                    previous, misses = candidate, misses + 1
                    if candidate:
                        anchor = candidate
                        locate.pending = True
                    return None

            if verified is not None:
                hit = await asyncio.to_thread(reward_waypoint, frame, threshold=.70,
                                              region=_drop_region(verified, .09, .08))
                if hit and _same_drop(hit, verified, horizontal=.055, vertical=.05):
                    verified = hit
                    fallback["tracked"] += 1
                    locate.verified_bearing = True
                    return hit
                verified = None

            # The deadline runs from the start of the approach. An unverified
            # high template score cannot restart it or win over a real waypoint.
            fallback["searches"] += 1
            candidates = await asyncio.to_thread(_relaxed_drop_candidates, frame)
            if not weak_candidates:
                weak_candidates = candidates
                weak_frame = frame
                weak_frame_at = frame.captured_at
                locate.pending = bool(candidates)
                return None
            if frame.captured_at == weak_frame_at:
                locate.pending = True
                return None
            stable = [(hit, old) for hit in candidates for old in weak_candidates if _same_drop(hit, old)]
            weak_candidates = []
            for hit, old in stable:
                evidence = await _drop_evidence(game, frame, hit, previous_frame=weak_frame, previous_hit=old)
                if not evidence:
                    continue
                fallback[evidence] += 1
                verified = hit
                locate.verified_bearing = True
                return hit
            return None

        try:
            return await approach_marker(game, locate, read_reward_prompt, timeout=timeout,
                                         error_code="hunter_reward_unreachable", confirm_twice=True, align_camera=True,
                                         reward_sweep=True, tracked_bearing_turn=True,
                                         align_offcenter=True, shoulder_offset=.14, fine_turn_fraction=.032,
                                         reward_turn_dwell=HUNTER_REWARD_TURN_DWELL, retry_reward_sweep=True)
        finally:
            report = getattr(game, "treasure_navigation_performance", None)
            if isinstance(report, dict):
                report["low_confidence_drop"] = fallback

    started = time.monotonic()
    deadline, confirmed, previous_frame, direction = started + timeout, 0, None, 1
    marker_frames, marker_frame, coexistence_logged = 0, None, False
    missing_frames, missing_frame = 0, None
    observations = []
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        reference = cv2.resize(frame.pixels, (1920, 1080))
        marker = reward_waypoint(frame)
        boss_visible = (health_fill(reference[20:105, 580:1340]) or 0) > 0.01
        # Read the interaction from this same frame. At close range the world
        # glyph can be hidden by the character, while the explicit label stays.
        interaction = reward_interaction(await game.texts(INTERACTION))
        if not interaction:
            confirmed = 0
        # Keep search-only frames too; early returns below otherwise hide the
        # evidence that explains why an approach timed out without movement.
        observations.append(
            {
                "seconds": round(time.monotonic() - started, 2),
                "marker": {
                    "x": round(marker.x, 3),
                    "y": round(marker.y, 3),
                    "score": round(float(marker.score), 3),
                }
                if marker
                else None,
                "interaction": interaction.text if interaction else None,
                "boss_visible": boss_visible,
            }
        )
        if marker is None:
            marker_frames = 0
        elif frame.captured_at != marker_frame:
            marker_frames += 1
            marker_frame = frame.captured_at
        # This routine starts after an independently confirmed clear. A fresh
        # drop remains actionable even if a bar appears; the bar alone cannot
        # tell a new encounter, phase transition and expired reward apart.
        if boss_visible:
            if not marker and not interaction:
                if frame.captured_at != missing_frame:
                    missing_frames += 1
                    missing_frame = frame.captured_at
                confirmed = 0
                if missing_frames >= 3:
                    # The drop may simply be outside the camera. Search without
                    # walking or attacking; the overall deadline still bounds it.
                    await turn(game, direction * 60)
                    missing_frames = 0
                await asyncio.sleep(0.3)
                continue
            missing_frames = 0
            if not interaction and marker_frames < 2:
                await asyncio.sleep(0.3)
                continue
            if not coexistence_logged:
                game.ctx.log("血条与掉落证据同时可见，继续核对收容交互；不以血条判断掉落失效")
                coexistence_logged = True
        else:
            missing_frames = 0
        if interaction:
            if previous_frame != frame.captured_at:
                confirmed += 1
                if confirmed >= 2:
                    return interaction
                previous_frame = frame.captured_at
            await asyncio.sleep(0.3)
            continue
        confirmed = 0
        if marker is None:
            await turn(game, direction * 60)
        elif (pointer := drop_pointer(frame, marker)) is not None:
            if abs(marker.x - .5) > .045:
                direction = 1 if marker.x > .5 else -1
            elif abs(pointer) > 4:
                direction = 1 if pointer > 0 else -1
            await turn(game, direction * 120)
        elif abs(marker.x - 0.5) > .045:
            direction = 1 if marker.x > 0.5 else -1
            await turn(game, direction * min(100, max(30, abs(marker.x - 0.5) * 250)))
        else:
            await game.browser.input.hold("w", 0.3)
            game.current = None
    await game.capture_evidence("hunter_reward_unreachable")
    raise TaskError(
        "hunter_reward_unreachable",
        "未在时限内确认 Boss 掉落交互，未点击领取",
        details={"observations": observations[-30:]},
    )


async def read_reward_prompt(game):
    return reward_interaction(await game.texts(INTERACTION))


async def inspect_reward(game, *, in_arena=False):
    """Open one observed interaction for diagnostics; never submit a resource claim."""
    from cloud_nte.game.modules.stamina.hunter_combat import hunter_arena_visible
    from cloud_nte.game.modules.stamina.reward_navigation import open_reward_panel
    from cloud_nte.game.modules.stamina.reward_panel import panel_visible

    if await panel_visible(game):
        return {"interaction": "领取奖励", "claim_submitted": False, "reward_verified": False}
    hits = await game.texts(EXIT_REGION)
    if any(h.score >= .75 and .25 < h.x < .75 and .22 < h.y < .58
           and "退出异象空间" in normalized_text(h.text) for h in hits):
        cancels = [h for h in hits if h.score >= .85 and normalized_text(h.text) == "取消"
                   and .29 < h.x < .48 and .58 < h.y < .75]
        if len(cancels) != 1:
            raise TaskError("hunter_cancel_missing", "未确认异象空间退出框的取消按钮")
        await game.tap(cancels[0].x, cancels[0].y)
        in_arena = True
        if await game.find("退出异象空间", EXIT_REGION, contains=True, fresh=True):
            raise TaskError("hunter_dialog_still_open", "取消后仍显示异象空间退出框")
    if not in_arena and not hunter_arena_visible(getattr(game, "current", None) or await game.frame(fresh=True)):
        await game.ensure_map()
    interaction = await approach_reward(game)
    if normalized_text(interaction.text) != "炭团的谢礼":
        raise TaskError("hunter_interaction_unverified", "未确认收容交互只打开面板，未发送 F")
    await open_reward_panel(game, interaction, read_prompt=read_reward_prompt, settle=.8,
                            allowed=("炭团的谢礼",), retry_drop_visible=reward_waypoint)
    await game.capture_evidence("hunter_reward_dialog")
    return {"interaction": interaction.text, "claim_submitted": False, "reward_verified": False}


def claim_feedback(hits):
    """Known post-submit feedback, including the observed expired-drop toast."""
    values = [normalized_text(h.text) for h in hits if h.score >= 0.85]
    if any("谢礼已被回收" in text for text in values):
        return "expired"
    if any(text in {"获得道具", "获得物品", "获得奖励", "奖励获得"} for text in values):
        return "reward"
    return None


async def wait_claim_feedback(game, *, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        feedback = claim_feedback(await game.texts((0.2, 0.08, 0.6, 0.5), fresh=True))
        if feedback == "expired":
            raise TaskError("hunter_drop_expired", "游戏提示谢礼已被回收，本轮未领取，不重复提交")
        if feedback == "reward":
            return
        await asyncio.sleep(0.3)
    await game.capture_evidence("hunter_claim_unconfirmed")
    raise TaskError("hunter_claim_unconfirmed", "已提交一次收容但未确认奖励，停止重复提交")


async def claim_reward(game, info, ledger, *, dialog_open=False):
    """Submit one observed 60-stamina claim; a pending submission is never replayed."""
    from cloud_nte.game.common.navigation import read_stamina

    pending = getattr(game.ctx, "hunter_claim_submission", None)
    if pending:
        raise TaskError("hunter_claim_pending", "本会话已提交收容，先核对结果，不重复点击")
    if not dialog_open:
        await inspect_reward(game, in_arena=info.get("hunter_arena_entered", False))
    try:
        before, capacity = await read_stamina(game, (.75, 0, .22, .10))
    except TaskError as error:
        if error.code != "stamina_unreadable":
            raise
        before, capacity = await read_stamina(game, (.81, .015, .09, .06))
    ledger.observe(before, capacity)
    if not ledger.affordable(before, 60):
        raise TaskError("stamina_budget", "体力或本轮预算不足，未提交收容")
    receipt = {
        "target_name": info["target_name"],
        "cost": 60,
        "before": before,
        "capacity": capacity,
        "claim_submitted": True,
        "reward_verified": False,
    }
    # Arm before dispatch: a timeout after mouse-down must not permit a second debit.
    from cloud_nte.game.modules.stamina.reward_panel import finish_submission, submit

    await submit(game, "hunter", info, ledger, before)
    game.ctx.hunter_claim_submission = receipt
    try:
        await wait_claim_feedback(game)
    except TaskError as error:
        if error.code == "hunter_drop_expired":
            # The game explicitly rejected this submission. Commit the outcome
            # before optional evidence capture, without creating a debit receipt.
            await finish_submission(game, expired=True)
            game.ctx.hunter_claim_submission = None
            await game.capture_evidence("hunter_drop_expired", fresh=False)
        raise
    receipt["reward_observed"] = True
    after = ledger.record_reward(game, before, 60, capacity)
    receipt.update(after=after, capacity=capacity, observed_at=ledger.observed_at, reward_verified=True)
    ledger.receipts.append(receipt)
    info["confirmed_claim"] = receipt
    game.ctx.emit(
        {
            "type": "step_result",
            "message": "实际领奖 · 追猎",
            "details": {
                "step": "stamina_claim",
                "status": "succeeded",
                "verified": True,
                "details": receipt,
            },
        }
    )
    await finish_submission(game)
    game.ctx.hunter_claim_submission = None
    await game.capture_evidence("hunter_claim_reward")
    if not await game.dismiss_reward():
        raise TaskError("hunter_reward_not_closed", "收容已确认，未确认奖励弹窗已关闭")
    return receipt
