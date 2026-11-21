"""Detect OK-NTE's weekly boss_claim reward on a fresh cloud frame."""

import asyncio
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina.reward_navigation import approach_marker, instance_prompt


@lru_cache(maxsize=1)
def detector():
    from openvino import Core

    path = Path(__file__).parent / "assets" / "weekly_reward" / "best.xml"
    return Core().compile_model(path, "CPU", {"INFERENCE_NUM_THREADS": 2})


def locate_reward(frame):
    model = detector()
    _, _, height, width = map(int, model.input().shape)
    x0, x1 = round(0.098437 * frame.width), round(0.896094 * frame.width)
    y0, y1 = round(0.104167 * frame.height), round(0.894444 * frame.height)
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
    if scores[idx] < 0.5:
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


async def approach_weekly_reward(game):
    async def locate(frame):
        return await asyncio.to_thread(locate_reward, frame)

    return await approach_marker(
        game,
        locate,
        instance_prompt,
        timeout=60,
        error_code="weekly_reward_unreachable",
        confirm_twice=True,
    )
