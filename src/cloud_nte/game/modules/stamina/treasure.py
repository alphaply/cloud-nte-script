"""Strict ordinary-instance reward glyphs from our own cloud-video captures."""

import asyncio
import math
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from cloud_nte.game.common.minimap import MINIMAP_BOTTOM
from cloud_nte.game.common.visual import TextHit, merge_marker_scales, normalized_text
from cloud_nte.runtime.browser import TaskError


@lru_cache(maxsize=1)
def templates():
    images = [
        cv2.imread(str(Path(__file__).parent / "assets" / f"{name}.png"), 0)
        for name in ("treasure", "treasure_far", "treasure_near", "treasure_compact_diamond")
    ]
    if any(image is None for image in images):
        raise TaskError("resource_missing", "副本宝箱标记素材缺失")
    return images


GLYPH_SCALES = (1, 0.95, 1.05, 0.9, 1.1, 1.15, 1.2)


@lru_cache(maxsize=8)
def _variants(width):
    result = []
    for source in templates():
        for factor in GLYPH_SCALES:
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


def reward_gray(frame, *, coarse=False):
    """Share the native prefilter and its half-size search image within one capture."""
    if not hasattr(frame, "_treasure_gray"):
        frame._treasure_gray = cv2.GaussianBlur(
            cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY), (3, 3), 0.5
        )
        frame._treasure_matches = {}
    if not coarse:
        return frame._treasure_gray
    if not hasattr(frame, "_treasure_gray_960"):
        frame._treasure_gray_960 = cv2.resize(
            frame._treasure_gray, (960, round(frame.height * 960 / frame.width)),
            interpolation=cv2.INTER_AREA,
        )
    return frame._treasure_gray_960


def _roi(frame, region):
    gray = reward_gray(frame)
    x, y, width, height = region
    left, top = int(x * frame.width), int(y * frame.height)
    return (
        left,
        top,
        gray[
            top : int((y + height) * frame.height), left : int((x + width) * frame.width)
        ],
    )


def _mask_hud(scores, frame, left, top, center_x, center_y):
    # Rectangular slices avoid allocating two full score-sized masks for every
    # template and scale. Coordinates describe the complete glyph's centre.
    h, w = scores.shape
    map_x = max(0, min(w, math.ceil(0.18 * frame.width - left - center_x)))
    map_y = max(0, min(h, math.ceil(MINIMAP_BOTTOM * frame.height - top - center_y)))
    scores[:map_y, :map_x] = -1
    key_x = max(0, min(w, math.ceil(0.67 * frame.width - left - center_x)))
    key_y = max(0, min(h, math.ceil(0.12 * frame.height - top - center_y)))
    scores[:key_y, key_x:] = -1


def _search_windows(frame, region, left, top, roi, *, core):
    variants = _variants(frame.width)
    if frame.width < 1280 or region[2] * region[3] <= .25:
        yield left, top, roi, variants
        return

    # Adjacent scales differ by less than a pixel or two at 540p. Propose
    # locations with two scales per source, then verify all sources at native size.
    # Different backdrops often make another source win the coarse pass.
    small = reward_gray(frame, coarse=True)
    view = SimpleNamespace(width=small.shape[1], height=small.shape[0])
    scale = frame.width / view.width
    height, width = roi.shape
    x, y = int(left / scale), int(top / scale)
    area = small[y:math.ceil((top + height) / scale), x:math.ceil((left + width) / scale)]
    coarse = _variants(view.width)
    peaks = []
    for index, (glyph, clasp, _, _) in enumerate(coarse):
        if GLYPH_SCALES[index % len(GLYPH_SCALES)] not in (1, 1.15):
            continue
        template = clasp if core else glyph
        h, w = template.shape
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
        _mask_hud(scores, view, x, y, w / 2, h / 2)
        _, score, _, (px, py) = cv2.minMaxLoc(scores)
        if score < (.68 if core else .58):
            continue
        cx = round((x + px + w / 2) * scale) - left
        cy = round((y + py + h / 2) * scale) - top
        if any(abs(cx - a) < 8 and abs(cy - b) < 8 for a, b in peaks):
            continue
        peaks.append((cx, cy))
        radius = round(38 * frame.width / 1920)
        dx, dy = max(0, cx - radius), max(0, cy - radius)
        patch = roi[dy:cy + radius, dx:cx + radius]
        yield left + dx, top + dy, patch, variants


def _matches(frame, region, *, core=False, minimum=.9):
    left, top, roi = _roi(frame, region)
    key = (core, region, max(.92, minimum))
    if key in frame._treasure_matches:
        return frame._treasure_matches[key]
    hits = []
    for x, y, area, variants in _search_windows(frame, region, left, top, roi, core=core):
        for glyph, clasp, x0, y0 in variants:
            h, w = glyph.shape
            if h > area.shape[0] or w > area.shape[1]:
                continue
            if not core:
                x0 = y0 = 0
            scores = cv2.matchTemplate(area, clasp if core else glyph, cv2.TM_CCOEFF_NORMED)
            _mask_hud(scores, frame, x, y, w / 2 - x0, h / 2 - y0)
            _, score, _, (px, py) = cv2.minMaxLoc(scores)
            if core:
                # A clasp alone never suffices: verify the surrounding full
                # diamond at the same position, then require distance/outline.
                px, py = px - x0, py - y0
                if (score < .90 or px < 0 or py < 0 or py + h > area.shape[0]
                        or px + w > area.shape[1]):
                    continue
                score = float(cv2.matchTemplate(
                    area[py:py + h, px:px + w], glyph, cv2.TM_CCOEFF_NORMED,
                )[0, 0])
            if score < .75:
                continue
            hits.append(TextHit(
                "treasure", score, (x + px + w / 2) / frame.width, (y + py + h / 2) / frame.height,
                w / frame.width, h / frame.height,
            ))
            if not core and score >= max(.92, minimum):
                frame._treasure_matches[key] = [hits[-1]]
                return [hits[-1]]
    hits = merge_marker_scales(hits)
    frame._treasure_matches[key] = hits
    return hits


def waypoints(frame, region, *, minimum=0.9):
    return [hit for hit in _matches(frame, region, minimum=minimum) if hit.score >= minimum]


def core_waypoints(frame, region):
    return _matches(frame, region, core=True)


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
    metres: float | None = None
    distance_frame: object = None


def _nearby_region(hit, region):
    x, y, width, height = region
    spread = 0.25 if hit.y >= 0.55 else 0.16
    left, top = max(x, hit.x - spread), max(y, hit.y - 0.13)
    right, bottom = min(x + width, hit.x + spread), min(y + height, hit.y + 0.17)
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


def compact_outline_visible(frame, hit):
    # The off-screen direction glyph carries no metre label. Its white
    # clasp is checked by core_waypoints; confirm both pink diamond tips
    # independently of the backdrop's luminance.
    if hit.y < .73 and .15 < hit.x < .85:
        return False
    radius = max(4, round(18 * frame.width / 1920))
    x, y = round(hit.x * frame.width), round(hit.y * frame.height)
    crop = frame.pixels[y - radius:y + radius, x - radius:x + radius]
    if crop.shape[:2] != (2 * radius, 2 * radius):
        return False
    b, g, r = cv2.split(crop.astype("int16"))
    pink = (r > 110) & (r > g + 20) & (b > g + 11) & (b > r * .46) & (b < r * 1.15)
    tip = max(2, round(radius * .72))
    return float(pink[:tip].mean()) >= .05 and float(pink[-tip:].mean()) >= .05


def bottom_direction_marker(frame, region):
    # Downsampling preserves the compact rim on compressed 1080p frames.
    if frame.width < 1280:
        return None
    x, y, w, h = region
    top, bottom = max(.76, y), min(.91, y+h)
    if bottom <= top:
        return None
    width = 960
    pixels = cv2.resize(frame.pixels, (width, round(frame.height*width/frame.width)),
                        interpolation=cv2.INTER_AREA)
    small = SimpleNamespace(width=width, height=pixels.shape[0], pixels=pixels)
    candidates = [hit for hit in core_waypoints(small, (x, top, w, bottom-top))
                  if hit.score >= .85 and compact_outline_visible(small, hit)]
    return candidates[0] if len(candidates) == 1 else None


async def observed_waypoints(game, region, tracker=None, *, frame=None):
    """Confirm weaker glyphs with the distance label or the off-screen outline.

    The compact directional glyph sits near a screen edge and can omit the
    metre label. Ordinary waypoints below the .90 shape gate still need their
    own label directly above the icon in the same frame.
    """
    if frame is None:
        frame = await game.frame()
    if tracker is not None and tracker.last_frame is frame:
        # Tracking can reuse the identity of a target, never the old picture.
        return []
    if tracker is not None and hasattr(frame, "pixels") and (
        tracker.last is None or tracker.last.y >= .76
    ):
        started = time.perf_counter()
        fast = await asyncio.to_thread(bottom_direction_marker, frame, region)
        tracker.shape_ms += (time.perf_counter() - started) * 1000
        if fast is not None:
            if tracker.last is None:
                tracker.global_searches += 1
            else:
                tracker.local_searches += 1
            return _accept(tracker, frame, [fast], verified=True)
    if tracker is not None and tracker.last is not None:
        tracker.local_searches += 1
        started = time.perf_counter()
        local = _nearby_region(tracker.last, region)
        candidates = await asyncio.to_thread(waypoints, frame, local, minimum=0.84)
        if not candidates:
            candidates = await asyncio.to_thread(core_waypoints, frame, local)
        tracker.shape_ms += (time.perf_counter() - started) * 1000
        if candidates:
            candidate = min(
                candidates,
                key=lambda hit: abs(hit.x - tracker.last.x) + abs(hit.y - tracker.last.y),
            )
            now = time.monotonic()
            compact = candidate.score >= .85 and compact_outline_visible(frame, candidate)
            if candidate.score >= .90 or compact:
                return _accept(tracker, frame, [candidate], verified=True)
            close_to_avatar = abs(candidate.x - 0.5) < 0.12 and candidate.y >= 0.48
            # Just below the avatar the compact glyph can point behind the
            # camera and lose its metre label. Reuse a recent local match only.
            close_track = (
                candidate.y >= .73 and candidate.score >= .85
                and now - tracker.last_seen_at <= 1.5 and now - tracker.verified_at <= 4
            )
            if close_track or (
                not close_to_avatar and now - tracker.last_seen_at <= 3.5
                and now - tracker.verified_at <= 8
            ):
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
    candidates = await asyncio.to_thread(waypoints, frame, region, minimum=0.84)
    strong = [hit for hit in candidates if hit.score >= 0.9]
    if not strong:
        core = await asyncio.to_thread(core_waypoints, frame, region)
        compact = [hit for hit in core if hit.score >= .85 and compact_outline_visible(frame, hit)]
        if len(compact) == 1:
            strong = compact
        candidates = core + candidates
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
        for label in labels:
            metres = _marker_metres(candidate, label)
            if metres is not None:
                if tracker is not None:
                    tracker.metres = metres
                    tracker.distance_frame = frame
                return [candidate]
    return []


def _marker_metres(marker, label):
    if label.score < 0.85 or abs(label.x - marker.x) > 0.014:
        return None
    if not 0.012 <= marker.y - label.y <= 0.05:
        return None
    text = normalized_text(label.text).lower()
    if re.fullmatch(r"\d{1,3}(?:\.\d)?m", text):
        return float(text[:-1])
    return None


async def waypoint_distance(game, frame, marker, tracker=None, *, enhance_small_text=False):
    """Read the small distance crop from the supplied frame, even if video advances."""
    left = max(0, round((marker.x - 0.029) * frame.width))
    right = min(frame.width, round((marker.x + 0.029) * frame.width))
    top = max(0, round((marker.y - 0.05) * frame.height))
    bottom = min(frame.height, round((marker.y - 0.009) * frame.height))
    if right <= left or bottom <= top:
        return None
    crop = frame.pixels[top:bottom, left:right]
    scale = max(1, (2880 if enhance_small_text else 1920) / frame.width)
    if scale > 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    crops = (crop,)
    if enhance_small_text:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        normalized = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
        _, white_text = cv2.threshold(gray, 159, 255, cv2.THRESH_BINARY)
        crops = tuple(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) for image in (normalized, white_text))
    for variant in crops:
        started = time.perf_counter()
        result = await asyncio.to_thread(game.vision.text, variant)
        if tracker is not None:
            tracker.distance_checks += 1
            tracker.distance_ms += (time.perf_counter() - started) * 1000
        for text, score, box in zip(result["texts"], result["scores"], result["boxes"]):
            x = (sum(point[0] for point in box) / len(box) / scale + left) / frame.width
            y = (sum(point[1] for point in box) / len(box) / scale + top) / frame.height
            metres = _marker_metres(marker, TextHit(text, score, x, y, 0, 0))
            if metres is not None:
                return metres
    return None


@lru_cache(maxsize=8)
def _prompt_template(width):
    template = cv2.imread(str(Path(__file__).parent / "assets" / "interaction_bubble.png"), 0)
    return cv2.resize(template, None, fx=width / 1920, fy=width / 1920)


def prompt_visible(frame):
    """Fast stop signal. Confirm the specific reward label after W is released."""
    if getattr(frame, "pixels", None) is None:
        return False
    h, w = frame.pixels.shape[:2]
    roi = frame.pixels[int(.38*h):int(.68*h), int(.58*w):int(.86*w)]
    if not roi.size:
        return False
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    template = _prompt_template(w)
    if gray.shape[0] < template.shape[0] or gray.shape[1] < template.shape[1]:
        return False
    return cv2.minMaxLoc(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))[1] >= .85


@lru_cache(maxsize=6)
def _keycap_template(width):
    image = cv2.imread(str(Path(__file__).parent / "assets" / "interaction_key.png"), 0)
    if image is None:
        return None
    return cv2.resize(image, None, fx=width / 1920, fy=width / 1920)


def interaction_key_visible(frame, *, ready_row=None):
    """Cheap F-key stop hint for chest, weekly and world portals."""
    pixels = getattr(frame, "pixels", None)
    if pixels is None:
        return False
    h, w = pixels.shape[:2]
    template = _keycap_template(w)
    if template is None:
        return False
    top, bottom = (.38, .68) if ready_row is None else (max(.38, ready_row-.035), min(.68, ready_row+.035))
    area = pixels[round(top*h):round(bottom*h), round(.54*w):round(.65*w)]
    if area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
        return False
    gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))
    if score < .77 or ready_row is None:
        return score >= .77
    # Normalized correlation also matches a dimmed F. Check the bright strokes
    # on the same row as the recognized reward before sending a second input.
    patch = gray[y:y + template.shape[0], x:x + template.shape[1]]
    bright = template >= np.percentile(template, 90)
    return float(np.median(patch[bright])) >= float(np.median(template[bright])) * .78


def domain_prompt_ready(frame, row):
    """The ordinary chest highlights the selected speech-bubble row in pink."""
    pixels = getattr(frame, "pixels", None)
    if pixels is None:
        return False
    h, w = pixels.shape[:2]
    icon = _prompt_template(w)
    area = pixels[round(max(.38, row-.035)*h):round(min(.68, row+.035)*h),
                  round(.58*w):round(.68*w)]
    ih, iw = icon.shape
    if area.shape[0] >= ih and area.shape[1] >= iw:
        gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, icon, cv2.TM_CCOEFF_NORMED))
        if score >= .85:
            # Sample the bar above the text, immediately to the right of the
            # icon. The F itself looked identical on both states in the NAS run.
            strip = area[y:y+max(1, ih//5), x+iw:x+iw+iw//2]
            if strip.size:
                hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
                return cv2.inRange(hsv, (155, 90, 130), (179, 255, 255)).mean() > 127
    return interaction_key_visible(frame, ready_row=row)
