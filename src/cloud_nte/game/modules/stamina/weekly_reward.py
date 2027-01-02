"""Detect OK-NTE's weekly boss_claim reward on a fresh cloud frame."""

import asyncio
import os
import time
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.core.resources import available_cpus
from cloud_nte.game.common.minimap import MINIMAP_BOTTOM, MINIMAP_RIGHT
from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.modules.stamina.reward_navigation import (
    REWARD_PROMPTS,
    approach_marker,
    move_camera_trusted,
)
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible, prompt_visible
from cloud_nte.runtime.browser import TaskError


@lru_cache(maxsize=1)
def detector():
    from openvino import Core

    path = Path(__file__).parent / "assets" / "weekly_reward" / "best.xml"
    threads = min(4, max(1, int(available_cpus(os.cpu_count() or 2))))
    return Core().compile_model(
        path, "CPU", {"INFERENCE_NUM_THREADS": threads, "PERFORMANCE_HINT": "LATENCY"}
    )


@lru_cache(maxsize=1)
def _coal_faces():
    directory = Path(__file__).parent / "assets" / "weekly_reward"
    faces = [load_template(directory / name, grayscale=True)
             for name in ("coal_face.png", "coal_lower_face.png")]
    return [tuple(cv2.resize(face, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) for face in faces)
            for s in (.24, .29, .35, .42, .5, .60, .72, .86, 1.03)]


def _gray_960(frame):
    if not hasattr(frame, "_weekly_gray_960"):
        frame._weekly_gray_960 = cv2.resize(cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY), (960, 540))
    return frame._weekly_gray_960


def _coal_candidate(frame):
    # The white eye rings on two stacked coal sprites remain visible when
    # the detector misses the dark silhouette. Require both faces, at scale.
    gray = _gray_960(frame)
    area = gray[140:455, 82:834]
    for face, lower_face in _coal_faces():
        h, w = face.shape
        scores = cv2.matchTemplate(area, face, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .76:
            continue
        lower = area[y+h:y+5*h, max(0, x-w):x+2*w]
        if lower.shape[0] < lower_face.shape[0] or lower.shape[1] < lower_face.shape[1]:
            continue
        if cv2.matchTemplate(lower, lower_face, cv2.TM_CCOEFF_NORMED).max() >= .65:
            return TextHit("coal_stack", score, (82+x+w/2)/960, (140+y+1.6*h)/540, 2*w/960, 4*h/540)
    # At a distance the two faces are only a few pixels across.
    for stack in _distant_coal():
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, stack, cv2.TM_CCOEFF_NORMED))
        if score >= .78:
            h, w = stack.shape
            return TextHit("coal_stack", score, (82+x+w/2)/960, (140+y+h/2)/540, w/960, h/540)
    return None


@lru_cache(maxsize=1)
def _distant_coal():
    directory = Path(__file__).parent / "assets" / "weekly_reward"
    images = [load_template(directory / name, grayscale=True)
              for name in ("coal_stack.png", "coal_side.png")]
    return [cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            for s in (.35, .42, .50, .60, .72, .86, 1.03, 1.16, 1.35, 1.6) for image in images]


def _candidate(frame, *, full_view=False, region=None, clipped_edge=False):
    model = detector()
    _, _, height, width = map(int, model.input().shape)
    x0, x1 = round(0.098437 * frame.width), round(0.896094 * frame.width)
    y0, y1 = round(0.104167 * frame.height), round(0.894444 * frame.height)
    if full_view:
        x0, y0, x1, y1 = 0, 0, frame.width, frame.height
    if region is not None:
        x0, y0, x1, y1 = (
            round(value * extent)
            for value, extent in zip(region, (frame.width, frame.height, frame.width, frame.height))
        )
    crop = frame.pixels[y0:y1, x0:x1].copy()
    ch, cw = crop.shape[:2]

    def _mask_hud(xf0, yf0, xf1, yf1):
        c0 = max(0, round(xf0 * frame.width) - x0)
        c1 = max(0, min(cw, round(xf1 * frame.width) - x0))
        r0 = max(0, round(yf0 * frame.height) - y0)
        r1 = max(0, min(ch, round(yf1 * frame.height) - y0))
        if r1 > r0 and c1 > c0:
            crop[r0:r1, c0:c1] = 114

    # Preserve the exit icon margin even when only a side crop is being searched.
    _mask_hud(0.0, 0.0, max(.22, MINIMAP_RIGHT), max(.28, MINIMAP_BOTTOM))
    _mask_hud(0.85, 0.0, 1.0, 0.16)  # Top-right bag & ESC buttons
    _mask_hud(0.87, 0.0, 1.0, 0.72)  # Right party avatars
    _mask_hud(0.74, 0.75, 1.0, 1.0)  # Bottom-right skill icons (G/E/Q)
    _mask_hud(0.0, 0.84, 1.0, 1.0)   # Bottom health & chat HUD
    scale = min(width / (x1 - x0), height / (y1 - y0))
    w, h = round((x1 - x0) * scale), round((y1 - y0) * scale)
    left, top = (width - w) // 2, (height - h) // 2
    canvas = np.full((height, width, 3), 114, np.uint8)
    view = cv2.resize(crop, (w, h))
    canvas[top : top + h, left : left + w] = view
    blob = cv2.dnn.blobFromImage(canvas, 1 / 255, swapRB=True)
    predictions = model(blob)[model.output()][0]
    scores = predictions[4]
    if region is not None:
        cx, cy, box_w, box_h = predictions[:4]
        frame_x = ((cx - left) / scale + x0) / frame.width
        frame_y = ((cy - top) / scale + y0) / frame.height
        box_width = box_w / (scale * frame.width)
        box_height = box_h / (scale * frame.height)
        within_crop = (left <= cx) & (cx < left + w) & (top <= cy) & (cy < top + h)
        if clipped_edge:
            # A close drop can fill a large box beyond the edge of the image.
            # This candidate only supplies a bearing for a short camera turn.
            clipped = (((.025 <= frame_x) & (frame_x <= .10) & (frame_x - box_width / 2 <= .015))
                       | ((.90 <= frame_x) & (frame_x <= .975) & (frame_x + box_width / 2 >= .985)))
            valid = (within_crop & clipped & (.31 <= frame_y) & (frame_y <= .74)
                     & (.065 <= box_width) & (box_width <= .29) & (.09 <= box_height) & (box_height <= .45))
        else:
            # Exclude large scenery and foreground before ranking distant coal.
            valid = (within_crop & (.10 < frame_x) & (frame_x < .86) & (.14 < frame_y) & (frame_y <= .66)
                     & (0 < box_width) & (box_width <= .105) & (0 < box_height) & (box_height <= .18))
        scores = np.where(valid, scores, -1.)
    idx = int(np.argmax(scores))
    minimum = .65 if clipped_edge else (.15 if region is not None else (.35 if full_view else .5))
    if scores[idx] < minimum:
        return None
    x, y, bw, bh = predictions[:4, idx]
    if not (left <= x < left + w and top <= y < top + h and bw > 0 and bh > 0):
        return None
    return TextHit(
        "boss_claim_edge" if clipped_edge else ("boss_claim_tile" if region is not None else "boss_claim"),
        float(scores[idx]),
        float(((x - left) / scale + x0) / frame.width),
        float(((y - top) / scale + y0) / frame.height),
        float(bw / (scale * frame.width)),
        float(bh / (scale * frame.height)),
    )


def locate_reward(frame):
    return _candidate(frame)


@lru_cache(maxsize=1)
def _exit_icon():
    return load_template(Path(__file__).parent / "assets" / "weekly_exit_hud.png", grayscale=True)


def in_weekly_arena(frame):
    corner = frame.pixels[:round(frame.height * 100 / 1080), :round(frame.width * 100 / 1920)]
    corner = cv2.cvtColor(cv2.resize(corner, (100, 100)), cv2.COLOR_BGR2GRAY)
    return cv2.matchTemplate(corner, _exit_icon(), cv2.TM_CCOEFF_NORMED).max() >= .55


WEEKLY_REWARD_TURN_DWELL = .35
MORPHIX_TILE_DELAY = 6.0


async def weekly_prompt(game):
    return await game.find(list(REWARD_PROMPTS), (.55, .40, .28, .26), contains=True, score=.85)


def _valid_drop(hit):
    return bool(
        hit
        and 0.10 < hit.x < 0.86
        and 0.14 < hit.y < 0.83
        and not (hit.x > 0.74 and hit.y > 0.75)
    )


def _edge_drop(hit):
    return bool(
        hit and ((hit.text == "boss_claim" and hit.score >= .78)
                 or (hit.text == "boss_claim_edge" and hit.score >= .65))
        and (.025 <= hit.x <= .10 or .86 <= hit.x <= .975)
        and .31 <= hit.y <= .74
    )


def _tile_drop(frame):
    regions = ((.09, .24, .58, .75), (.42, .24, .90, .75))
    best = None
    for reads, region in enumerate(regions, 1):
        hit = _candidate(frame, region=region)
        if _valid_drop(hit) and (best is None or hit.score > best.score):
            best = hit
            if hit.score >= .45:
                break
    return best, reads


def _clipped_edge_drop(frame):
    gray = cv2.resize(_gray_960(frame), (480, 270), interpolation=cv2.INTER_AREA)
    sides = ((gray[96:170, :62], (0, .32, .25, .80)), (gray[96:170, -62:], (.75, .32, 1, .80)))
    hits = [_candidate(frame, region=region, clipped_edge=True) for band, region in sides
            if (band < 27).mean() >= .09]
    return max((hit for hit in hits if _edge_drop(hit)), key=lambda hit: hit.score, default=None), len(hits)


def reward_drop_visible(frame):
    return in_weekly_arena(frame) and _valid_drop(locate_reward(frame))


def _drop_patch(gray, hit):
    x, y = round(hit.x*960), round(hit.y*540)
    w, h = max(6, round(hit.width*960*.42)), max(6, round(hit.height*540*.42))
    return gray[max(0,y-h):y+h, max(0,x-w):x+w].copy()


def _track_drop(gray, patch, hit, *, min_score=.69):
    x, y = round(hit.x*960), round(hit.y*540)
    h, w = patch.shape
    left, top = max(65, x-w//2-75), max(65, y-h//2-43)
    area = gray[top:min(450,y+h//2+43), left:min(844,x+w//2+75)]
    best = None
    for scale in (1., 1.10, 1.22, .90):
        template = cv2.resize(patch, None, fx=scale, fy=scale)
        th, tw = template.shape
        if th > area.shape[0] or tw > area.shape[1]:
            continue
        _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
        if score >= min_score and (best is None or score > best.score):
            best = TextHit("tracked_coal", score, (left+dx+tw/2)/960, (top+dy+th/2)/540,
                           tw/(.84*960), th/(.84*540))
    return best


def _morphix_center_direction(frame):
    # In this arena the outer red floor surrounds the gold-painted middle.
    # Check the nearby floor as well as the paint farther ahead before strafing.
    view = cv2.resize(frame.pixels, (480, 270), interpolation=cv2.INTER_AREA)
    hue, saturation, value = cv2.split(cv2.cvtColor(view, cv2.COLOR_BGR2HSV))
    gold = (13 <= hue) & (hue <= 39) & (saturation >= 85) & (value >= 112)
    red = ((hue <= 9) | (hue >= 165)) & (saturation >= 80) & (value >= 38)
    feet = np.s_[210:232, 215:265]
    wood = ((hue <= 43) | (hue >= 155)) & (saturation >= 24) & (value >= 22)
    sky = (84 <= hue) & (hue <= 129) & (saturation >= 30) & (value >= 85)
    if gold[feet].mean() < .18 and red[feet].mean() < .40:
        # From the outer boards the painted center can also be straight ahead.
        # Require the broad paint on both sides of the avatar and unbroken floor
        # in both flanks of the forward lane before taking a bounded step.
        paint = gold | (red & (saturation >= 100) & (value >= 70))
        center = [paint[110:150, x:x + 36].mean() for x in (157, 194, 247, 285)]
        boards = wood | ((112 <= hue) & (hue <= 154) & (value <= 88))
        lanes = [boards[y:y + 20, x:x + 40].mean()
                 for x in (159, 279) for y in (152, 176, 200)]
        if min(center) >= .18 and np.mean(center) >= .28 and min(lanes) >= .82:
            return "w"
    if wood[feet].mean() >= .45:
        # The outer boards can be too dark for the painted-floor test. If one
        # side opens into the sky, move only across a continuous lane away from it.
        left_sky = sky[170:222, 70:205].mean()
        right_sky = sky[170:222, 270:405].mean()
        for key, start, own_sky, opposite_sky in (
            ("a", 70, left_sky, right_sky), ("d", 270, right_sky, left_sky),
        ):
            if own_sky <= .06 and opposite_sky >= .32:
                lane = wood[185:229, start:start + 135]
                if min(part.mean() for part in np.hsplit(lane, 3)) >= .70:
                    return key
    if red[feet].mean() < .50 or gold[feet].mean() > .18:
        return None
    left = gold[150:188, 35:150].mean()
    right = gold[150:188, 325:425].mean()
    if max(left, right) < .40 or abs(left - right) < .28:
        return None
    direction, lanes = ("a", (70, 115, 160, 205)) if left > right else ("d", (270, 315, 360, 405))
    floor = red | gold
    if min(floor[185:229, x1:x2].mean() for x1, x2 in zip(lanes, lanes[1:])) < .70:
        return None
    return direction


def _debtor_reposition_direction(frame):
    # In this arena the green tatami panels show where a lateral step has room.
    view = cv2.resize(frame.pixels, (480, 270), interpolation=cv2.INTER_AREA)
    hue, saturation, value = cv2.split(cv2.cvtColor(view, cv2.COLOR_BGR2HSV))
    tatami = (33 <= hue) & (hue <= 89) & (saturation >= 18) & (value >= 50)
    boards = (88 <= hue) & (hue <= 135) & (saturation >= 20) & (value >= 15)
    railing = ((hue <= 22) | (hue >= 169)) & (saturation >= 65) & (value >= 40)
    front, behind = np.s_[149:204, 77:401], np.s_[201:241, 77:401]
    # A nearby rail and its dark walkway span the foreground. Backing away
    # from the rail stays within the visible aisle or the adjacent tatami.
    if (min(part.mean() for part in np.hsplit(railing[88:201, 77:401], 3)) >= .07
            and min(part.mean() for part in np.hsplit(boards[front], 3)) >= .35
            and min(part.mean() for part in np.hsplit((tatami | boards)[behind], 3)) >= .60):
        return "s"
    underfoot = tatami[211:232, 210:268].mean()
    if not .30 <= underfoot <= .60:
        return None
    right = tatami[184:225, 270:405]
    if min(lane.mean() for lane in np.hsplit(right, 3)) < .68:
        return None
    return "d"


def _debtor_view_points_down(frame):
    view = cv2.resize(frame.pixels, (480, 270), interpolation=cv2.INTER_AREA)
    hue, saturation, value = cv2.split(cv2.cvtColor(view, cv2.COLOR_BGR2HSV))
    tatami = (33 <= hue) & (hue <= 89) & (saturation >= 18) & (value >= 43)
    return max(tatami[20:55, 95:212].mean(), tatami[20:55, 270:405].mean()) >= .40


async def _raise_debtor_view(game):
    previous = None
    raised = 0
    for _ in range(3):
        frame = await game.frame(fresh=True)
        if (not in_weekly_arena(frame) or interaction_key_visible(frame)
                or prompt_visible(frame) or not _debtor_view_points_down(frame)):
            break
        if previous is None or frame.captured_at <= previous:
            previous = frame.captured_at
            continue
        previous = frame.captured_at
        await game.checkpoint()
        if not await move_camera_trusted(game, 0, -.35):
            break
        raised += 1
        game.current = None
        if raised == 1:
            game.ctx.log("讨债人镜头仍朝向脚下，抬起视角后重新核对场地")
    return raised


async def _reposition_for_weekly_search(game, target_name, direction_reader, frame):
    direction = direction_reader(frame)
    if direction is None:
        return None
    fresh = await game.frame(fresh=True)
    if (fresh.captured_at <= frame.captured_at or not in_weekly_arena(fresh)
            or interaction_key_visible(fresh) or prompt_visible(fresh)
            or direction_reader(fresh) != direction):
        return None
    await game.checkpoint()
    movement = {"s": "后撤", "w": "向场地中间走", "a": "横移", "d": "横移"}[direction]
    game.ctx.log(f"{target_name} 已确认{direction.upper()}方向有连续地面，{movement}后重新找领奖")
    await game.browser.input.hold(direction, {"s": 1.55, "w": 1.9}.get(direction, 2.15))
    game.current = None
    if direction == "s":
        arrived = await game.frame(fresh=True)
        if in_weekly_arena(arrived) and not (interaction_key_visible(arrived) or prompt_visible(arrived)):
            await game.tap(.5, .5, button="middle", settle=.35)
    return direction


async def approach_weekly_reward(game, *, target_name=None, timeout=90, search_timeout=180):
    direction_reader = {"墨菲克斯": _morphix_center_direction, "讨债人": _debtor_reposition_direction}.get(target_name)
    pitch_adjustments = await _raise_debtor_view(game) if target_name == "讨债人" else 0
    previous = None
    misses = 0
    patch = anchor = None
    tracked_frames = 0
    fast_tracks = detector_reads = tile_reads = tile_matches = clipped_reads = clipped_matches = 0

    missing_hud = 0
    zoom_after_reposition = False
    early_tile_at = time.monotonic() + MORPHIX_TILE_DELAY if target_name == "墨菲克斯" else float("inf")

    async def reposition(frame):
        nonlocal previous, misses, patch, anchor, tracked_frames, zoom_after_reposition
        direction = await _reposition_for_weekly_search(game, target_name, direction_reader, frame)
        if direction:
            previous = patch = anchor = None
            misses = tracked_frames = 0
            zoom_after_reposition = target_name == "墨菲克斯"
        return direction

    def check_arena(frame):
        nonlocal missing_hud
        missing_hud = 0 if in_weekly_arena(frame) else missing_hud + 1
        if missing_hud >= 3:
            raise TaskError("weekly_arena_lost", "连续三帧未见巡礼场地退出标识，已停止搜索")
        return missing_hud == 0

    async def locate(frame):
        nonlocal previous, misses, patch, anchor, tracked_frames
        nonlocal fast_tracks, detector_reads, tile_reads, tile_matches, clipped_reads, clipped_matches
        locate.turn_only = False
        gray = None
        if patch is not None:
            gray = _gray_960(frame)
        if patch is not None and tracked_frames < 5:
            tracked = _track_drop(gray, patch, anchor, min_score=.84)
            if (_valid_drop(tracked) and abs(tracked.x - anchor.x) <= .05
                    and abs(tracked.y - anchor.y) <= .045):
                anchor = tracked
                tracked_frames += 1
                fast_tracks += 1
                locate.pending = False
                return tracked
        # One full-view inference covers both the centre and clipped bearings.
        # Never retry the same frame with the almost identical centre crop.
        detector_reads += 1
        hit = await asyncio.to_thread(_candidate, frame, full_view=True)
        edge = _edge_drop(hit)
        zoom = zoom_after_reposition or getattr(locate, "wide_scan", False) or time.monotonic() >= early_tile_at
        if _valid_drop(hit) or edge:
            misses = 0
        else:
            misses += 1
            # Search alternate misses, starting one frame earlier during
            # zoom so a coal hit can save both tile inferences. Always give
            # pending evidence a second fresh frame on the same detector.
            check_coal = misses % 2 == (1 if zoom else 0)
            if (previous and previous.text == "coal_stack") or (not previous and check_coal):
                hit = await asyncio.to_thread(_coal_candidate, frame)
        if zoom and not (_valid_drop(hit) or edge):
            # Spend at most two extra inferences here: use either edge crops
            # or tiles, never both. Keep a pending pair on the same detector.
            reads = 0
            if target_name == "墨菲克斯" and (
                (previous and previous.text == "boss_claim_edge") or (not previous and misses % 2 == 0)
            ):
                hit, reads = await asyncio.to_thread(_clipped_edge_drop, frame)
                clipped_reads += reads
                edge = _edge_drop(hit)
            if not reads:
                if not tile_reads and target_name == "墨菲克斯" and getattr(game, "ctx", None):
                    game.ctx.log("墨菲克斯全图尚未确认炭团，分区放大并复核两帧")
                tile_reads += 1
                hit, reads = await asyncio.to_thread(_tile_drop, frame)
            detector_reads += reads
        if not (_valid_drop(hit) or edge):
            previous = None
            locate.pending = False
            if patch is not None and tracked_frames < 8:
                tracked_frames += 1
                tracked = _track_drop(gray, patch, anchor)
                if _valid_drop(tracked):
                    anchor = tracked
                    return tracked
            return None
        stable = previous and abs(previous.x-hit.x) < .025 and abs(previous.y-hit.y) < .035
        if hit.text == "boss_claim_tile":
            # The same bearing must be visible on both frames, with at least
            # one usable score. A single weak tile cannot send movement.
            paired = stable and previous.text == hit.text
            enough = paired and max(previous.score, hit.score) >= .30
            if not enough:
                previous = hit
                locate.pending = hit.score >= .30 and not paired
                return None
            tile_matches += 1
        if not edge and anchor is not None and tracked_frames < 8:
            stable = stable or (abs(anchor.x-hit.x) < .04 and abs(anchor.y-hit.y) < .04)
        previous = hit
        locate.pending = (edge or hit.text == "coal_stack" or hit.score < .55) and not stable
        if locate.pending:
            return None
        if edge:
            locate.turn_only = True
            if hit.text == "boss_claim_edge":
                clipped_matches += 1
        elif hasattr(frame, "pixels"):
            if gray is None:
                gray = _gray_960(frame)
            patch, anchor, tracked_frames = _drop_patch(gray, hit), hit, 0
        return hit

    try:
        return await approach_marker(
            game,
            locate,
            weekly_prompt,
            timeout=timeout,
            search_timeout=search_timeout,
            error_code="weekly_reward_unreachable",
            confirm_twice=False,
            sweep_when_lost=True,
            short_sweep=True,
            align_offcenter=True,
            fine_turn_fraction=.032,
            shoulder_offset=.16,
            reward_sweep=True,
            tracked_bearing_turn=True,
            near_y=0.76,
            near_bottom_y=0.83,
            near_lease=0.32,
            default_lease=2.4,
            check_scene=check_arena,
            reposition_from_edge=reposition if direction_reader else None,
            reward_turn_dwell=WEEKLY_REWARD_TURN_DWELL,
            retry_reward_sweep=True,
        )
    finally:
        report = getattr(game, "treasure_navigation_performance", None)
        if isinstance(report, dict):
            report.update(weekly_fast_tracks=fast_tracks, weekly_detector_reads=detector_reads,
                          weekly_tile_reads=tile_reads, weekly_tile_matches=tile_matches,
                          weekly_clipped_reads=clipped_reads, weekly_clipped_matches=clipped_matches)
            if target_name == "讨债人":
                report["weekly_pitch_adjustments"] = pitch_adjustments
