"""Detect OK-NTE's weekly boss_claim reward on a fresh cloud frame."""

import asyncio
import os
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina.reward_navigation import REWARD_PROMPTS, approach_marker
from cloud_nte.runtime.browser import TaskError


@lru_cache(maxsize=1)
def detector():
    from openvino import Core

    path = Path(__file__).parent / "assets" / "weekly_reward" / "best.xml"
    threads = min(4, max(2, os.cpu_count() or 2))
    return Core().compile_model(
        path, "CPU", {"INFERENCE_NUM_THREADS": threads, "PERFORMANCE_HINT": "LATENCY"}
    )


def _candidate(frame, *, full_view=False):
    model = detector()
    _, _, height, width = map(int, model.input().shape)
    x0, x1 = round(0.098437 * frame.width), round(0.896094 * frame.width)
    y0, y1 = round(0.104167 * frame.height), round(0.894444 * frame.height)
    if full_view:
        x0, y0, x1, y1 = 0, 0, frame.width, frame.height
    crop = frame.pixels[y0:y1, x0:x1].copy()
    ch, cw = crop.shape[:2]

    def _mask_hud(xf0, yf0, xf1, yf1):
        c0 = max(0, round(xf0 * frame.width) - x0)
        c1 = max(0, min(cw, round(xf1 * frame.width) - x0))
        r0 = max(0, round(yf0 * frame.height) - y0)
        r1 = max(0, min(ch, round(yf1 * frame.height) - y0))
        if r1 > r0 and c1 > c0:
            crop[r0:r1, c0:c1] = 114

    _mask_hud(0.0, 0.0, 0.22, 0.28)  # Top-left minimap & exit icon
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
    idx = int(np.argmax(scores))
    if scores[idx] < (0.35 if full_view else 0.5):
        return None
    x, y, bw, bh = predictions[:4, idx]
    if not (left <= x < left + w and top <= y < top + h and bw > 0 and bh > 0):
        return None
    return TextHit(
        "boss_claim",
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
    return cv2.imread(str(Path(__file__).parent / "assets" / "weekly_exit_hud.png"), cv2.IMREAD_GRAYSCALE)


def in_weekly_arena(frame):
    corner = frame.pixels[:round(frame.height * 100 / 1080), :round(frame.width * 100 / 1920)]
    corner = cv2.cvtColor(cv2.resize(corner, (100, 100)), cv2.COLOR_BGR2GRAY)
    return cv2.matchTemplate(corner, _exit_icon(), cv2.TM_CCOEFF_NORMED).max() >= .55


WEEKLY_REWARD_PROMPTS = (*REWARD_PROMPTS, "炭团的谢礼")


async def weekly_prompt(game):
    return await game.find(list(WEEKLY_REWARD_PROMPTS), (.55, .40, .28, .26), score=.85)


def _valid_drop(hit):
    return bool(
        hit
        and 0.10 < hit.x < 0.86
        and 0.14 < hit.y < 0.83
        and not (hit.x > 0.74 and hit.y > 0.75)
    )


async def approach_weekly_reward(game, *, timeout=60, search_timeout=120):
    previous = None
    full_view = False

    missing_hud = 0

    def check_arena(frame):
        nonlocal missing_hud
        missing_hud = 0 if in_weekly_arena(frame) else missing_hud + 1
        if missing_hud >= 3:
            raise TaskError("weekly_arena_lost", "连续三帧未见巡礼场地退出标识，已停止搜索")
        return missing_hud == 0

    async def locate(frame):
        nonlocal previous, full_view
        if not full_view:
            hit = await asyncio.to_thread(locate_reward, frame)
            if not _valid_drop(hit):
                hit = None
            full_view = hit is None
            locate.pending = full_view
            return hit
        # Keep scanning in full_view once active; weekly best.xml expects the full 16:9 frame.
        # Resetting back to full_view=False on misses doubled per-cycle detection latency.
        hit = await asyncio.to_thread(_candidate, frame, full_view=True)
        if not _valid_drop(hit):
            previous = None
            locate.pending = False
            return None
        stable = previous and abs(previous.x-hit.x) < .025 and abs(previous.y-hit.y) < .035
        previous = hit
        locate.pending = hit.score < .5 and not stable
        return None if locate.pending else hit

    return await approach_marker(
        game,
        locate,
        weekly_prompt,
        timeout=timeout,
        search_timeout=search_timeout,
        error_code="weekly_reward_unreachable",
        confirm_twice=True,
        sweep_when_lost=True,
        short_sweep=True,
        align_offcenter=True,
        prefer_keyboard_rotate=True,
        near_y=0.76,
        near_bottom_y=0.83,
        near_lease=0.32,
        default_lease=2.4,
        check_scene=check_arena,
    )
