"""Strict ordinary-instance reward glyphs from our own cloud-video captures."""

import asyncio
import math
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import TextHit, merge_marker_scales, normalized_text


@lru_cache(maxsize=1)
def templates():
    images = [
        cv2.imread(str(Path(__file__).parent / "assets" / f"{name}.png"), 0)
        for name in ("treasure", "treasure_far", "treasure_near", "treasure_compact_diamond")
    ]
    if any(image is None for image in images):
        raise TaskError("resource_missing", "副本宝箱标记素材缺失")
    return images


@lru_cache(maxsize=8)
def _variants(width):
    result = []
    for source in templates():
        for factor in (1, 0.95, 1.05, 0.9, 1.1, 1.15, 1.2):
            scale = width / 1920 * factor
            source_variant = cv2.resize(
                source, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
            h, w = source_variant.shape
            x0, x1 = round(w * 0.17), round(w * 0.83)
            y0, y1 = round(h * 0.25), round(h * 0.75)
            result.append(
                (
                    cv2.GaussianBlur(source_variant, (3, 3), 0.5),
                    cv2.GaussianBlur(source_variant[y0:y1, x0:x1], (3, 3), 0.5),
                    x0,
                    y0,
                )
            )
    return result


def _roi(frame, region):
    if not hasattr(frame, "_treasure_gray"):
        frame._treasure_gray = cv2.GaussianBlur(
            cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY), (3, 3), 0.5
        )
        frame._treasure_matches = {}
    x, y, width, height = region
    left, top = int(x * frame.width), int(y * frame.height)
    return (
        left,
        top,
        frame._treasure_gray[
            top : int((y + height) * frame.height), left : int((x + width) * frame.width)
        ],
    )


def _mask_hud(scores, frame, left, top, center_x, center_y):
    # Rectangular slices avoid allocating two full score-sized masks for every
    # template and scale. Coordinates describe the complete glyph's centre.
    h, w = scores.shape
    map_x = max(0, min(w, math.ceil(0.18 * frame.width - left - center_x)))
    map_y = max(0, min(h, math.ceil(0.25 * frame.height - top - center_y)))
    scores[:map_y, :map_x] = -1
    key_x = max(0, min(w, math.ceil(0.67 * frame.width - left - center_x)))
    key_y = max(0, min(h, math.ceil(0.12 * frame.height - top - center_y)))
    scores[:key_y, key_x:] = -1


def waypoints(frame, region, *, minimum=0.9):
    left, top, roi = _roi(frame, region)
    key = ("whole", region)
    if key in frame._treasure_matches:
        return [hit for hit in frame._treasure_matches[key] if hit.score >= minimum]
    hits = []
    for glyph, _, _, _ in _variants(frame.width):
        h, w = glyph.shape
        if h > roi.shape[0] or w > roi.shape[1]:
            continue
        scores = cv2.matchTemplate(roi, glyph, cv2.TM_CCOEFF_NORMED)
        _mask_hud(scores, frame, left, top, w / 2, h / 2)
        _, score, _, (px, py) = cv2.minMaxLoc(scores)
        if score >= 0.75:
            hits.append(
                TextHit(
                    "treasure",
                    score,
                    (left + px + w / 2) / frame.width,
                    (top + py + h / 2) / frame.height,
                    w / frame.width,
                    h / frame.height,
                )
            )
    hits = merge_marker_scales(hits)
    frame._treasure_matches[key] = hits
    return [hit for hit in hits if hit.score >= minimum]


def core_waypoints(frame, region):
    """Recover the stable chest clasp, retaining the surrounding shape check.

    The near marker's animated diamond/background can change whole-template
    correlation even though its white chest interior remains unchanged. A core
    alone is too small to trust: correlate the entire glyph at the same point
    as well. The caller must still verify its distance label before movement.
    """
    left, top, roi = _roi(frame, region)
    key = ("core", region)
    if key in frame._treasure_matches:
        return frame._treasure_matches[key]
    hits = []
    for glyph, core, x0, y0 in _variants(frame.width):
        h, w = glyph.shape
        if h > roi.shape[0] or w > roi.shape[1]:
            continue
        scores = cv2.matchTemplate(roi, core, cv2.TM_CCOEFF_NORMED)
        _mask_hud(scores, frame, left, top, w / 2 - x0, h / 2 - y0)
        _, core_score, _, (px, py) = cv2.minMaxLoc(scores)
        if core_score < 0.9:
            continue
        px, py = px - x0, py - y0
        if px < 0 or py < 0 or py + h > roi.shape[0] or px + w > roi.shape[1]:
            continue
        shape_score = float(
            cv2.matchTemplate(roi[py : py + h, px : px + w], glyph, cv2.TM_CCOEFF_NORMED)[0, 0]
        )
        if shape_score >= 0.75:
            hits.append(
                TextHit(
                    "treasure",
                    shape_score,
                    (left + px + w / 2) / frame.width,
                    (top + py + h / 2) / frame.height,
                    w / frame.width,
                    h / frame.height,
                )
            )
    hits = merge_marker_scales(hits)
    frame._treasure_matches[key] = hits
    return hits


@dataclass
class TreasureTracker:
    last: TextHit | None = None
    last_seen_at: float = 0
    verified_at: float = 0
    last_frame: object = None
    misses: int = 0
    local_searches: int = 0
    global_searches: int = 0
    tracked_frames: int = 0
    distance_checks: int = 0
    shape_ms: float = 0
    distance_ms: float = 0


def _nearby_region(hit, region):
    x, y, width, height = region
    left, top = max(x, hit.x - 0.16), max(y, hit.y - 0.13)
    right, bottom = min(x + width, hit.x + 0.16), min(y + height, hit.y + 0.13)
    return (left, top, right - left, bottom - top)


def _accept(tracker, frame, hits, *, verified):
    if tracker is not None and hits:
        tracker.last = hits[0]
        tracker.last_seen_at = time.monotonic()
        tracker.last_frame = frame
        tracker.misses = 0
        if verified:
            tracker.verified_at = tracker.last_seen_at
        else:
            tracker.tracked_frames += 1
    return hits


async def observed_waypoints(game, region, tracker=None):
    """Confirm a resampled glyph with its own distance label in the same frame.

    Cloud compression can move a true chest below the strict .90 shape gate.
    A weaker shape alone never supplies movement: require a high-confidence
    metre label directly above it, not an unrelated distance elsewhere.
    """
    frame = await game.frame()
    if tracker is not None and tracker.last_frame is frame:
        # Tracking can reuse the identity of a target, never the old picture.
        return []
    if tracker is not None and tracker.last is not None:
        tracker.local_searches += 1
        started = time.perf_counter()
        local = _nearby_region(tracker.last, region)
        candidates = waypoints(frame, local, minimum=0.84)
        if not candidates:
            candidates = core_waypoints(frame, local)
        tracker.shape_ms += (time.perf_counter() - started) * 1000
        if candidates:
            candidate = min(
                candidates,
                key=lambda hit: abs(hit.x - tracker.last.x) + abs(hit.y - tracker.last.y),
            )
            now = time.monotonic()
            if candidate.score >= 0.9:
                return _accept(tracker, frame, [candidate], verified=True)
            if now - tracker.last_seen_at <= 3.5 and now - tracker.verified_at <= 8:
                # Every frame still contains a matching whole/core shape near
                # the confirmed target. Re-read its distance periodically, not
                # once per small aim/movement step.
                return _accept(tracker, frame, [candidate], verified=False)
            verified = await _distance_verified(game, frame, [candidate], tracker)
            if verified:
                return _accept(tracker, frame, verified, verified=True)
        tracker.misses += 1
        if tracker.misses < 2:
            return []
    if tracker is not None:
        tracker.global_searches += 1
    started = time.perf_counter()
    candidates = waypoints(frame, region, minimum=0.84)
    strong = [hit for hit in candidates if hit.score >= 0.9]
    if not strong:
        # The interior plus surrounding shape carries more evidence than a
        # weak whole-shape peak. Check those candidates before background peaks.
        candidates = core_waypoints(frame, region) + candidates
    if tracker is not None:
        tracker.shape_ms += (time.perf_counter() - started) * 1000
    if strong:
        return _accept(tracker, frame, strong, verified=True)
    confirmed = await _distance_verified(game, frame, candidates, tracker)
    return _accept(tracker, frame, confirmed, verified=True)


async def _distance_labels(game, frame, region):
    native = await game.texts(region)
    if frame.width >= 1920 or any(
        label.score >= 0.85
        and re.fullmatch(r"\d{1,3}(?:\.\d)?m", normalized_text(label.text).lower())
        for label in native
    ):
        return native
    # A real 720p replay read the tiny "3m" as "Im". Normalize just this
    # 74x30-ish crop to the reference text size, not the entire game frame.
    x, y, width, height = region
    left, top = int(x * frame.width), int(y * frame.height)
    crop = frame.pixels[
        top : int((y + height) * frame.height), left : int((x + width) * frame.width)
    ]
    scale = 1920 / frame.width
    crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    recognized = await asyncio.to_thread(game.vision.text, crop)
    game.ctx.emit({"type": "metric", "details": {"ocr_ms": round(recognized["latency_ms"], 1)}})
    return native + [
        TextHit(
            text,
            score,
            (sum(p[0] for p in box) / len(box) / scale + left) / frame.width,
            (sum(p[1] for p in box) / len(box) / scale + top) / frame.height,
            (max(p[0] for p in box) - min(p[0] for p in box)) / scale / frame.width,
            (max(p[1] for p in box) - min(p[1] for p in box)) / scale / frame.height,
        )
        for text, score, box in zip(recognized["texts"], recognized["scores"], recognized["boxes"])
    ]


async def _distance_verified(game, frame, candidates, tracker=None):
    # Core and whole-shape variants can describe the same glyph with slightly
    # different centres. Keep the strongest whole-shape anchor for OCR, while
    # preserving the core-supported group's priority. Do not OCR it twice.
    grouped = []
    for candidate in candidates:
        index = next(
            (
                index
                for index, hit in enumerate(grouped)
                if abs(candidate.x - hit.x) < 0.006 and abs(candidate.y - hit.y) < 0.01
            ),
            None,
        )
        if index is None:
            grouped.append(candidate)
        elif candidate.score > grouped[index].score:
            grouped[index] = candidate
    for candidate in grouped[:2]:
        left = max(0, candidate.x - 0.029)
        top = max(0, candidate.y - 0.05)
        started = time.perf_counter()
        labels = await _distance_labels(game, frame, (left, top, min(0.058, 1 - left), 0.041))
        if tracker is not None:
            tracker.distance_checks += 1
            tracker.distance_ms += (time.perf_counter() - started) * 1000
        if any(
            label.score >= 0.85
            and re.fullmatch(r"\d{1,3}(?:\.\d)?m", normalized_text(label.text).lower())
            and abs(label.x - candidate.x) <= 0.014
            and 0.012 <= candidate.y - label.y <= 0.05
            for label in labels
        ):
            return [candidate]
    return []
