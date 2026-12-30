"""Enumerate the visible, four-column game album; retain thumbnail identity on resume."""

import asyncio
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.bagel.bagel import COMPOSE, crop, open_picker, stop
from cloud_nte.runtime.browser import TaskError

GRID_TOP, GRID_BOTTOM = 0.124, 0.852
CENTERS = (0.150, 0.382, 0.614, 0.846)


@lru_cache(maxsize=1)
def backdrop():
    return load_template(Path(__file__).resolve().parents[2] / "assets" / "bagel_picker_background.png")


def signature(image):
    return cv2.resize(image, (12, 7), interpolation=cv2.INTER_AREA).tobytes().hex()


def matches(left, right, tolerance=14):
    a = np.frombuffer(bytes.fromhex(left), np.uint8).astype(float)
    b = np.frombuffer(bytes.fromhex(right), np.uint8)
    return a.shape == b.shape and np.abs(a - b).mean() < tolerance


def visible_photos(pixels):
    height, width = pixels.shape[:2]
    top, bottom = round(height * GRID_TOP), round(height * GRID_BOTTOM)
    grid = pixels[top:bottom]
    reference = cv2.resize(backdrop(), (width, len(grid)))
    difference = np.max(cv2.absdiff(grid, reference), axis=2)
    centers = [round(width * x) for x in CENTERS]
    half = round(width * 0.096)
    occupied = np.column_stack(
        [(difference[:, x - half : x + half] > 19).mean(axis=1) > 0.24 for x in centers]
    )
    # Individual scanlines can resemble the translucent backdrop. Bridge only
    # short gaps inside a thumbnail, leaving the gutters between rows intact.
    rows = cv2.morphologyEx(
        occupied.any(axis=1).astype(np.uint8)[:, None],
        cv2.MORPH_CLOSE,
        np.ones((max(1, round(0.005 * height)), 1), np.uint8),
    )
    edges = np.flatnonzero(np.diff(np.r_[0, rows[:, 0], 0]))
    photos = []
    for start, end in zip(edges[::2], edges[1::2]):
        if not 0.206 * height < end - start < 0.239 * height:
            continue
        y = (top + (start + end) / 2) / height
        for col, x in enumerate(CENTERS):
            if occupied[start:end, col].mean() < 0.65:
                break
            stamp = signature(crop(pixels, (x - 0.091, y - 0.087, 0.182, 0.174)))
            photos.append((stamp, x, y))
    if not photos and occupied.mean() > 0.035:
        raise stop("相册中有内容，但缩略图位置未确认")
    return photos


def overlap(previous, page):
    sizes = [
        n
        for n in range(4, min(len(previous), len(page)) + 1, 4)
        if all(matches(a, b) for a, b in zip(previous[-n:], page[:n]))
    ]
    if len(sizes) != 1:
        raise stop("相册翻页后无法唯一核对相邻照片")
    return sizes[0]


async def _tap_and_confirm_photo(game, x, y):
    await game.tap(x, y, settle=.65)
    # The game's active thumbnail has a pink frame at the left edge.
    pixels = (await game.frame(fresh=True)).pixels
    band = crop(pixels, (x - 0.12, y - 0.08, 0.028, 0.16))
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    pink = cv2.inRange(hsv, (150, 65, 140), (179, 255, 255)) > 0
    if pink.mean(axis=0).max() < 0.48:
        raise stop("未确认选中本次拍摄的照片")


async def album(game, select=None, *, relocated=False):
    # Each opening of the selector starts at its first row.
    all_stamps = []
    last_page = None
    last_nonempty_page = []
    last_page_start = 0
    for _ in range(12):
        page = visible_photos((await game.frame(fresh=True)).pixels)
        if not page and last_page is None:
            for _ in range(4):
                await asyncio.sleep(0.75)
                page = visible_photos((await game.frame(fresh=True)).pixels)
                if page:
                    break
        stamps = [item[0] for item in page]
        if (
            last_page is not None
            and len(stamps) == len(last_page)
            and all(matches(a, b) for a, b in zip(stamps, last_page))
        ):
            break
        if last_page is not None and not page:
            break
        common = overlap(all_stamps, stamps) if last_page is not None else 0
        start = len(all_stamps) - common
        all_stamps.extend(stamps[common:])
        if page:
            last_nonempty_page = page
            last_page_start = start
        if select and "from_end" not in select and start <= select["index"] < len(all_stamps):
            stamp, x, y = page[select["index"] - start]
            # Camera preview crops and picker thumbnails use different scales.
            tolerance = 36 if select.get("preview") else 14
            if matches(stamp, select["stamp"], tolerance=tolerance):
                await _tap_and_confirm_photo(game, x, y)
                return all_stamps
        if len(stamps) < 12 and last_page is None:
            break
        if not page:
            break
        last_page = stamps
        await game.scroll(360, x=0.5, y=0.64)
    if select:
        tolerance = 36 if select.get("preview") else 14
        target = len(all_stamps) - int(select["from_end"]) if "from_end" in select else select["index"]
        candidates = [i for i, stamp in enumerate(all_stamps) if matches(stamp, select["stamp"], tolerance)]
        if target not in candidates:
            if len(candidates) == 1 and not relocated:
                target = candidates[0]
            else:
                raise TaskError("bagel_photo_missing",
                                f"当前相册有 {len(all_stamps)} 张，找到 {len(candidates)} 张与待发照片匹配",
                                details={"empty": not all_stamps, "candidates": len(candidates)})
        local = target - last_page_start
        if page and 0 <= local < len(last_nonempty_page):
            _, x, y = last_nonempty_page[local]
            await _tap_and_confirm_photo(game, x, y)
        elif not relocated:
            # The only match was on an earlier page. Reopen and verify the exact thumbnail.
            await game.press("Escape")
            await game.wait_text("发布帖子", COMPOSE)
            await open_picker(game)
            return await album(game, {"index": target, "stamp": all_stamps[target]}, relocated=True)
        else:
            raise TaskError(
                "bagel_photo_missing",
                "相册中的照片已改变，未选择旧照片",
            )
    return all_stamps
