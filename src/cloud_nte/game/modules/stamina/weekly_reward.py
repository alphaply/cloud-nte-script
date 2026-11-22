"""Detect OK-NTE's weekly boss_claim reward on a fresh cloud frame."""

import asyncio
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
    return Core().compile_model(path, "CPU", {"INFERENCE_NUM_THREADS": 2})


def _candidate(frame, *, full_view=False):
    model = detector()
    _, _, height, width = map(int, model.input().shape)
    x0, x1 = round(0.098437 * frame.width), round(0.896094 * frame.width)
    y0, y1 = round(0.104167 * frame.height), round(0.894444 * frame.height)
    if full_view:
        x0, y0, x1, y1 = 0, 0, frame.width, frame.height
    crop = frame.pixels[y0:y1, x0:x1].copy()
    crop[: round(0.240 * frame.height) - y0, : round(0.145 * frame.width) - x0] = 114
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
        ((x - left) / scale + x0) / frame.width,
        ((y - top) / scale + y0) / frame.height,
        bw / (scale * frame.width),
        bh / (scale * frame.height),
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


async def approach_weekly_reward(game):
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
            full_view = hit is None
            locate.pending = full_view
            return hit
        # Only search at the additional scale after a confirmed clear. Exclude HUD
        # detections and require weaker candidates to persist across fresh frames.
        hit = await asyncio.to_thread(_candidate, frame, full_view=True)
        if not hit or not (.10 < hit.x < .89 and .105 < hit.y < .89):
            previous = None
            full_view = False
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
        timeout=60,
        error_code="weekly_reward_unreachable",
        confirm_twice=True,
        sweep_when_lost=True,
        check_scene=check_arena,
    )
