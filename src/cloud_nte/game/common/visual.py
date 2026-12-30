"""Observed game frames and bounded actions, independent of desktop automation APIs."""

import asyncio
import inspect
import math
import re
import time
import unicodedata
from asyncio import timeout
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.async_api import Error as PlaywrightError

from cloud_nte.game.common.minimap import (
    LEGACY_MINIMAP_CENTER,
    MINIMAP_CENTER,
    MINIMAP_ICON_SCALE,
    MINIMAP_SCALE,
)
from cloud_nte.runtime.browser import (
    CloudSite,
    TaskError,
    browser_read_failure,
    ensure_png_bytes,
    game_session_failure,
)

if TYPE_CHECKING:
    from cloud_nte.orchestration.tasks import TaskContext

Region = tuple[float, float, float, float]
FULL: Region = (0, 0, 1, 0.98)  # Exclude the bottom game UID from normal OCR.
GUIDE_TITLE: Region = (0.04, 0, 0.25, 0.12)
GUIDE_ACTIVITY: Region = (0.13, 0.20, 0.19, 0.10)
GUIDE_DOMAIN_TABS: Region = (0.10, 0.075, 0.88, 0.125)
GUIDE_CLOSE: Region = (0.926, 0.022, 0.057, 0.080)
REWARD_TITLES = ["获得物品", "获得奖励", "奖励获得", "获得道具"]
REWARD_TITLE_REGION: Region = (0.2, 0.08, 0.6, 0.5)
REWARD_CLOSE_REGION: Region = (0.30, 0.70, 0.40, 0.25)


def normalized_text(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def load_template(path: Path, *, grayscale=False, optional=False):
    """Let Python open Unicode paths even on Windows builds with narrow OpenCV file APIs."""
    import cv2
    import numpy as np

    try:
        data = path.read_bytes()
        mode = cv2.IMREAD_GRAYSCALE if grayscale else cv2.IMREAD_COLOR
        image = cv2.imdecode(np.frombuffer(data, np.uint8), mode)
        if image is None:
            raise ValueError("Invalid template image")
        return image
    except (OSError, ValueError, cv2.error) as exc:
        if optional:
            return None
        if isinstance(exc, FileNotFoundError):
            code, reason, message = "resource_missing", "missing", "找不到游戏识别素材"
        elif isinstance(exc, OSError):
            code, reason, message = "resource_unreadable", "read_failed", "无法读取游戏识别素材"
        else:
            code, reason, message = "resource_unreadable", "decode_failed", "无法解码游戏识别素材"
        raise TaskError(
            code, f"{message}：{path.name}", details={"resource": path.name, "reason": reason}
        ) from exc


@dataclass(frozen=True)
class TextHit:
    text: str
    score: float
    x: float
    y: float
    width: float
    height: float


def merge_marker_scales(hits: list[TextHit]) -> list[TextHit]:
    """Keep the strongest observation of each marker, not one per template scale.

    Require both box overlap and near-identical centers. Adjacent real markers
    can overlap visually and must still remain separate candidates.
    """
    kept = []
    for hit in sorted(hits, key=lambda item: item.score, reverse=True):
        duplicate = False
        for previous in kept:
            if (
                hit.text != previous.text
                or abs(hit.x - previous.x) > 0.15 * min(hit.width, previous.width)
                or abs(hit.y - previous.y) > 0.15 * min(hit.height, previous.height)
            ):
                continue
            width = max(
                0,
                min(hit.x + hit.width / 2, previous.x + previous.width / 2)
                - max(hit.x - hit.width / 2, previous.x - previous.width / 2),
            )
            height = max(
                0,
                min(hit.y + hit.height / 2, previous.y + previous.height / 2)
                - max(hit.y - hit.height / 2, previous.y - previous.height / 2),
            )
            intersection = width * height
            union = hit.width * hit.height + previous.width * previous.height - intersection
            if union > 0 and intersection / union >= 0.6:
                duplicate = True
                break
        if not duplicate:
            kept.append(hit)
    return kept


def pixel_roi(region: Region, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
    x, y, width, height = region
    return (
        int(x * frame_width),
        int(y * frame_height),
        int(width * frame_width),
        int(height * frame_height),
    )


@dataclass
class GameFrame:
    pixels: object
    data: bytes
    width: int
    height: int
    captured_at: float
    regions: dict[Region, list[TextHit]] = field(default_factory=dict)
    video_frames: int | None = None
    stale: bool = False
    after_interruption: bool = False

    def reuse_regions(self, previous: "GameFrame"):
        if (self.width, self.height) != (previous.width, previous.height):
            return
        for region, hits in previous.regions.items():
            x, y, width, height = pixel_roi(region, self.width, self.height)
            crop = (slice(y, y + height), slice(x, x + width))
            if (self.pixels[crop] == previous.pixels[crop]).all():
                self.regions[region] = hits


async def _region_hits(game, frame: GameFrame, region: Region, reader) -> list[TextHit]:
    roi = pixel_roi(region, frame.width, frame.height)
    recognized = await asyncio.to_thread(reader, frame.pixels, roi)
    game.ctx.emit(
        {
            "type": "metric",
            "details": {
                "ocr_ms": round(recognized["latency_ms"], 1),
                "ocr_cache_hit": recognized.get("cache_hit", False),
                "screenshot_ms": round(game.browser.frames.last_latency_ms, 1),
            },
        }
    )
    return [
        TextHit(
            text,
            score,
            (sum(point[0] for point in box) / len(box) + roi[0]) / frame.width,
            (sum(point[1] for point in box) / len(box) + roi[1]) / frame.height,
            (max(point[0] for point in box) - min(point[0] for point in box)) / frame.width,
            (max(point[1] for point in box) - min(point[1] for point in box)) / frame.height,
        )
        for text, score, box in zip(recognized["texts"], recognized["scores"], recognized["boxes"])
    ]


async def focus_details(game):
    """Read only DOM metadata, never editor contents."""
    page = getattr(getattr(game, "browser", None), "page", None)
    if not callable(getattr(page, "evaluate", None)):
        return {}
    try:
        info = await page.evaluate("""() => {
            const a = document.activeElement;
            return {has_focus: document.hasFocus(), active_tag: a?.tagName || "",
                    active_id: a?.id || "", active_class: String(a?.className || "").slice(0, 120)};
        }""")
        return info if isinstance(info, dict) else {}
    except (PlaywrightError, TypeError, TimeoutError):
        return {}


async def ensure_game_focus(game):
    page = getattr(getattr(game, "browser", None), "page", None)
    if inspect.iscoroutinefunction(getattr(page, "bring_to_front", None)):
        await page.bring_to_front()
    if inspect.iscoroutinefunction(getattr(page, "evaluate", None)):
        await page.evaluate("""() => {
            const root = document.getElementById("gameVideo");
            if (root && !root.contains(document.activeElement)) {
                if (!root.hasAttribute("tabindex")) root.tabIndex = -1;
                root.focus({preventScroll: true});
            }
        }""")


def low_cpu(game):
    return getattr(getattr(game, "ctx", None), "ocr_profile", None) == "low_cpu"


# A transient browser read may leave the last decoded frame usable for a short
# status check. It must never be used as a movement target after this window.
STALE_FRAME_MAX_AGE_SECONDS = 2.5
STALE_FRAME_BACKOFF_SECONDS = 0.25


class VisualGame:
    _frame_handler = None

    @contextmanager
    def handle_frames(self, handler):
        """Scope a modal handler to one active module, including its nested waits."""
        previous, self._frame_handler = self._frame_handler, handler
        try:
            yield
        finally:
            self._frame_handler = previous

    def __init__(self, ctx: "TaskContext"):
        self.ctx, self.browser = ctx, ctx.browser
        self.site = CloudSite(ctx.browser)
        self.vision = ctx.vision()
        self.current: GameFrame | None = None
        self.evidence: dict[str, str] = {}
        self.step_results: list[dict] = []
        self.last_progress = time.monotonic()
        self.last_video: tuple[float, int] | None = None

    async def checkpoint(self):
        for attempt in (1, 2):
            try:
                async with timeout(8):
                    await self.site.require_identity(self.ctx.expected_uid)
                    video = await self.site.video_status()
                break
            except (PlaywrightError, TimeoutError) as error:
                stopped = game_session_failure(self.browser, error)
                if stopped is not None:
                    raise stopped from error
                controller = getattr(self.browser, "input", None)
                if (
                    attempt == 1
                    and browser_read_failure(error)
                    and not getattr(controller, "held", None)
                ):
                    await asyncio.sleep(0.25)
                    continue
                if isinstance(error, PlaywrightError):
                    raise
                raise TaskError(
                    "browser_timeout",
                    "核对账号与视频状态超时，已停止后续输入",
                    details={"browser_operation": "game_checkpoint", "read_attempts": attempt},
                ) from error
        progress = (video["current_time"], video["frames"] - video.get("dropped_frames", 0))
        if self.last_video is None or (
            progress[0] > self.last_video[0] and progress[1] > self.last_video[1]
        ):
            self.last_progress = time.monotonic()
        elif time.monotonic() - self.last_progress > 15:
            raise TaskError("video_stalled", "云游戏画面超过 15 秒未推进，已停止操作")
        self.last_video = progress

    async def frame(self, fresh=False, *, include_overlay=False) -> GameFrame:
        await self.checkpoint()
        if fresh or include_overlay or self.current is None:
            previous = self.current
            capture_args = {"game_only": True}
            if include_overlay:
                capture_args["include_overlay"] = True
            # Own the retry budget here so a fallback read cannot replay an input.
            if hasattr(self.browser.frames, "_capture_game"):
                capture_args["max_game_capture_attempts"] = 1
            try:
                data = await self.browser.frames.capture(**capture_args)
            except TaskError as error:
                controller = getattr(self.browser, "input", None)
                if (getattr(controller, "held", None) or error.code != "game_frame_capture_failed"
                        or error.details.get("browser_failure") not in {
                            "timeout", "screenshot_unavailable", "frame_context_changed"
                        }):
                    raise
                if (previous is not None
                        and time.monotonic() - previous.captured_at <= STALE_FRAME_MAX_AGE_SECONDS):
                    self.current = replace(previous, stale=True)
                    setattr(self.browser, "stale_game_frame", True)
                    emit = getattr(self.ctx, "emit", None)
                    if callable(emit):
                        emit(
                            {
                                "type": "metric",
                                "details": {
                                    "stale_frame_reused": True,
                                    "stale_frame_age_ms": round(
                                        (time.monotonic() - previous.captured_at) * 1000, 1
                                    ),
                                    "stale_frame_backoff_ms": round(STALE_FRAME_BACKOFF_SECONDS * 1000),
                                },
                            }
                        )
                    await asyncio.sleep(STALE_FRAME_BACKOFF_SECONDS)
                    return self.current
                if not low_cpu(self):
                    raise
                await asyncio.sleep(STALE_FRAME_BACKOFF_SECONDS)
                await self.checkpoint()
                if getattr(controller, "held", None):
                    raise
                if hasattr(self.browser.frames, "game_capture_retries"):
                    self.browser.frames.game_capture_retries += 1
                data = await self.browser.frames.capture(**capture_args)
            pixels = self.vision.decode(data)
            height, width = pixels.shape[:2]
            video_frames = getattr(self.browser.frames, "last_game_video_frames", None)
            if video_frames is None and self.last_video:
                video_frames = self.last_video[1]
            self.current = GameFrame(
                pixels, data, width, height, time.monotonic(), video_frames=video_frames
            )
            self.current._immutable_pixels = True
            setattr(self.browser, "stale_game_frame", False)
            self.ctx._last_game_frame = data
            if not include_overlay and (handler := self._frame_handler):
                # A handler can take its own fresh captures. Never intercept
                # those recursively or pass a pre-modal frame to the caller.
                with self.handle_frames(None):
                    if await handler(self):
                        self.current.after_interruption = True
        return self.current

    async def texts(self, region: Region = FULL, *, fresh=False) -> list[TextHit]:
        # Reading another crop of the same verified capture needs no new DOM or video query.
        # Each fresh capture and each input still checks the account and video.
        frame = None if fresh else getattr(self, "current", None)
        if frame is None:
            frame = await self.frame(fresh=fresh)
        if region not in frame.regions:
            frame.regions[region] = await _region_hits(self, frame, region, self.vision.text)
        return frame.regions[region]

    async def strip_texts(self, region: Region) -> list[TextHit]:
        """Keep a narrow crop at native size. Vision caches it separately from scaled OCR."""
        frame = self.current or await self.frame()
        return await _region_hits(self, frame, region, self.vision.text_strip)

    async def find(
        self,
        labels: str | list[str],
        region: Region = FULL,
        *,
        contains=False,
        fresh=False,
        score=0.75,
    ) -> TextHit | None:
        wanted = [
            normalized_text(value) for value in ([labels] if isinstance(labels, str) else labels)
        ]
        for hit in await self.texts(region, fresh=fresh):
            value = normalized_text(hit.text)
            if hit.score >= score and any(
                label in value if contains else label == value for label in wanted
            ):
                return hit
        return None

    async def markers(self, name: str, region: Region, *, fresh=False) -> list[TextHit]:
        """Match small, self-captured UI indicators at the current frame scale."""
        import cv2

        if name not in {
            "bp_claimed",
            "bp_free_claimed",
            "bp_level_one",
            "activity_claimed",
            "treasure",
            "house_furniture",
            "map_phone",
            "map_tower",
            "map_tower_cap",
            "minimap_bookshop",
            "minimap_fountain",
            "minimap_tower",
            "dialog_skip",
            "owner_goal",
            "gift_liked",
            "pearl_currency",
        }:
            raise ValueError("Unknown game indicator")
        frame = await self.frame(fresh=fresh)
        if name == "treasure":
            from cloud_nte.game.modules.stamina.treasure import waypoints

            return waypoints(frame, region)
        template = load_template(Path(__file__).resolve().parents[1] / "assets" / f"{name}.png")
        scale = frame.width / 1920
        native_template = template
        template = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        x, y, width, height = region
        left, top = int(x * frame.width), int(y * frame.height)
        roi = frame.pixels[
            top : int((y + height) * frame.height), left : int((x + width) * frame.width)
        ]
        color_roi = roi
        h, w = template.shape[:2]
        if h > roi.shape[0] or w > roi.shape[1]:
            return []
        if name == "map_tower_cap":
            # Only the named owner's small map ROI uses this partial glyph.
            # Its red upper ring and white spire survive player-arrow occlusion.
            gray = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (3, 3), 0.5)
            template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            candidates = []
            for factor in (0.95, 1, 1.05):
                variant = cv2.resize(template, None, fx=factor, fy=factor)
                variant = cv2.GaussianBlur(variant, (3, 3), 0.5)
                vh, vw = variant.shape
                if vh > gray.shape[0] or vw > gray.shape[1]:
                    continue
                scores = cv2.matchTemplate(gray, variant, cv2.TM_CCOEFF_NORMED)
                for _ in range(12):
                    _, maximum, _, (px, py) = cv2.minMaxLoc(scores)
                    if maximum < 0.85:
                        break
                    patch = color_roi[py : py + vh, px : px + vw]
                    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                    red = (
                        ((hsv[:, :, 0] < 12) | (hsv[:, :, 0] > 170))
                        & (hsv[:, :, 1] > 75)
                        & (hsv[:, :, 2] > 100)
                    )
                    if red.mean() >= 0.15:
                        candidates.append(
                            TextHit(
                                name,
                                maximum,
                                (left + px + vw / 2) / frame.width,
                                (top + py + vh / 2) / frame.height,
                                vw / frame.width,
                                vh / frame.height,
                            )
                        )
                    scores[
                        max(0, py - vh // 2) : py + vh // 2 + 1,
                        max(0, px - vw // 2) : px + vw // 2 + 1,
                    ] = -1
            candidates = merge_marker_scales(candidates)
            if not candidates or candidates[0].score < 0.95:
                return []
            if len(candidates) > 1 and candidates[0].score - candidates[1].score < 0.1:
                return []
            return candidates[:1]
        if name in {"treasure", "map_phone", "map_tower", "dialog_skip"} or name.startswith(
            "minimap_"
        ):
            roi = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            if name == "map_tower":
                # 720p cloud video resamples the thin tower outline. Match a
                # lightly filtered shape at adjacent sizes, retaining 0.88 and
                # the caller's separate named-panel check before teleporting.
                roi = cv2.GaussianBlur(roi, (3, 3), 0.5)
            # The waypoint grows slightly when it becomes an off-screen arrow.
            hits = []
            factors = {
                "dialog_skip": (0.9, 0.95, 1),
                "treasure": (0.95, 1, 1.05, 1.1, 1.15),
                "map_tower": (0.95, 1, 1.05),
            }.get(name, (1,))
            if name.startswith("minimap_"):
                factors = (1, MINIMAP_ICON_SCALE)
            variants = []
            for factor in factors:
                if name.startswith("minimap_") and factor != 1:
                    # Enlarge at 1080p first. At 720p scaling the already rounded
                    # template loses a row of the tower and drops below .88.
                    icon = cv2.cvtColor(native_template, cv2.COLOR_BGR2GRAY)
                    ih, iw = icon.shape
                    icon = cv2.resize(icon, (round(iw * factor), round(ih * factor)))
                    # An odd glyph height at 540p otherwise rounds differently
                    # across OpenCV backends. Explicitly keep the last half row.
                    size = tuple(int(n * scale + 0.5) for n in icon.shape[::-1])
                    variant = cv2.resize(icon, size, interpolation=cv2.INTER_AREA)
                else:
                    variant = cv2.resize(template, None, fx=factor, fy=factor)
                if name == "map_tower":
                    variant = cv2.GaussianBlur(variant, (3, 3), 0.5)
                vh, vw = variant.shape[:2]
                if vh > roi.shape[0] or vw > roi.shape[1]:
                    continue
                variants.append((factor, variant))
                scores = cv2.matchTemplate(roi, variant, cv2.TM_CCOEFF_NORMED)
                limit = {"map_tower": 12, "map_phone": 2, "minimap_bookshop": 2}.get(name, 1)
                for _ in range(limit):
                    _, maximum, _, point = cv2.minMaxLoc(scores)
                    if maximum < (0.75 if name == "treasure" else 0.88):
                        break
                    px, py = point
                    hits.append(
                        TextHit(
                            name,
                            maximum,
                            (left + px + vw / 2) / frame.width,
                            (top + py + vh / 2) / frame.height,
                            vw / frame.width,
                            vh / frame.height,
                        )
                    )
                    scores[
                        max(0, py - vh // 2) : py + vh // 2 + 1,
                        max(0, px - vw // 2) : px + vw // 2 + 1,
                    ] = -1
            if hits or name not in {"minimap_bookshop", "minimap_fountain", "minimap_tower"}:
                return merge_marker_scales(hits)
            for factor, template in variants:
                h, w = template.shape
                center = LEGACY_MINIMAP_CENTER if factor == 1 else MINIMAP_CENTER
                radius_scale = 1 if factor == 1 else MINIMAP_SCALE
                if name == "minimap_tower" and factor == MINIMAP_ICON_SCALE:
                    # The arrow and then the cafe marker overlap the right of
                    # the tower all the way to the turn towards the door.
                    part = template[:, : round(w * 16 / 36)]
                    scores = cv2.matchTemplate(roi, part, cv2.TM_CCOEFF_NORMED)
                    _, peak, _, (px, py) = cv2.minMaxLoc(scores)
                    cx, cy = left + px + w / 2, top + py + h / 2
                    if not (peak >= 0.93 and 110 <= cx / scale <= 165 and 148 <= cy / scale <= 178):
                        continue
                    scores[
                        max(0, py - h // 2) : py + h // 2 + 1,
                        max(0, px - w // 2) : px + w // 2 + 1,
                    ] = -1
                    if peak - cv2.minMaxLoc(scores)[1] >= 0.15:
                        hits.append(
                            TextHit(name, peak, cx / frame.width, cy / frame.height,
                                    w / frame.width, h / frame.height)
                        )
                if name == "minimap_bookshop":
                    # The player arrow covers opposite ends of the bookshop on
                    # entry and exit. These fragments only identify the overlap.
                    for offset, end in ((0, h // 2), (h // 2, h)):
                        scores = cv2.matchTemplate(roi, template[offset:end], cv2.TM_CCOEFF_NORMED)
                        _, peak, _, (px, py) = cv2.minMaxLoc(scores)
                        cx, cy = left + px + w / 2, top + py - offset + h / 2
                        if (
                            peak < 0.95
                            or math.dist((cx / scale, cy / scale), center) > 27 * radius_scale
                        ):
                            continue
                        scores[
                            max(0, py - h // 2) : py + h // 2 + 1,
                            max(0, px - w // 2) : px + w // 2 + 1,
                        ] = -1
                        if peak - cv2.minMaxLoc(scores)[1] >= 0.12:
                            hits.append(
                                TextHit(
                                    name,
                                    peak,
                                    cx / frame.width,
                                    cy / frame.height,
                                    w / frame.width,
                                    h / frame.height,
                                )
                            )
                if name == "minimap_fountain":
                    # Nearby character portraits can cover the left of this glyph.
                    # Its complete right edge remains distinctive; require a higher
                    # score, a unique location and the observed gold foreground.
                    offset = round(w * 12 / 22)
                    for part_height, required, gap, rim_only in (
                        (h, 0.94, 0.06, False),
                        (round(h * 12 / 23), 0.95, 0.1, True),
                    ):
                        # The minimap rim also clips the bottom of the glyph. Its
                        # top-right fragment needs stricter matching and must lie
                        # at that rim; it cannot identify a general interior icon.
                        part = template[:part_height, offset:]
                        scores = cv2.matchTemplate(roi, part, cv2.TM_CCOEFF_NORMED)
                        _, maximum, _, (px, py) = cv2.minMaxLoc(scores)
                        scores[max(0, py - h) : py + h + 1, max(0, px - w) : px + w + 1] = -1
                        second = cv2.minMaxLoc(scores)[1]
                        patch = color_roi[py : py + part_height, px : px + part.shape[1]]
                        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                        gold = cv2.inRange(hsv, (15, 60, 100), (40, 255, 255))
                        cx, cy = left + px - offset + w / 2, top + py + h / 2
                        if (
                            rim_only
                            and not 88
                            <= math.dist((cx / scale, cy / scale), center) / radius_scale
                            <= 112
                        ):
                            continue
                        if (
                            maximum >= required
                            and maximum - second >= gap
                            # The circular boundary can clip the gold foreground
                            # as well as the glyph outline (16/120 pixels in a live
                            # frame). Keep the stricter shape, uniqueness and rim
                            # constraints when allowing this smaller colored area.
                            and (gold > 0).mean() >= (0.12 if rim_only else 0.15)
                        ):
                            hits.append(
                                TextHit(
                                    name,
                                    maximum,
                                    cx / frame.width,
                                    cy / frame.height,
                                    w / frame.width,
                                    h / frame.height,
                                )
                            )
                            break
            return merge_marker_scales(hits)
        # The free reward's selected card changes the badge background. Match
        # its colored check shape, retaining a strict threshold and row bounds.
        scores = (
            1 - cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
            if name == "bp_free_claimed"
            else cv2.matchTemplate(roi, template, cv2.TM_SQDIFF_NORMED)
        )
        hits = []
        for _ in range(30):
            minimum, _, point, _ = cv2.minMaxLoc(scores)
            if 1 - minimum < 0.9:
                break
            px, py = point
            hits.append(
                TextHit(
                    name,
                    1 - minimum,
                    (left + px + w / 2) / frame.width,
                    (top + py + h / 2) / frame.height,
                    w / frame.width,
                    h / frame.height,
                )
            )
            scores[max(0, py - h // 2) : py + h // 2 + 1, max(0, px - w // 2) : px + w // 2 + 1] = 1
        return hits

    async def wait_text(
        self,
        labels: str | list[str],
        region: Region = FULL,
        *,
        timeout=None,
        contains=False,
        after_frame: GameFrame | None = None,
        include_overlay=False,
    ) -> TextHit:
        if timeout is None:
            timeout = 35 if getattr(self.ctx, "ocr_profile", "balanced") == "low_cpu" else 20
        started = time.monotonic()
        deadline = started + timeout
        unchanged = misses = 0
        while time.monotonic() < deadline:
            if after_frame is not None or include_overlay:
                current = (
                    await self.frame(fresh=True, include_overlay=True)
                    if include_overlay
                    else await self.frame(fresh=True)
                )
                if after_frame is not None and current.data == after_frame.data:
                    unchanged += 1
                    await asyncio.sleep(0.6)
                    continue
            hit = await self.find(
                labels, region, fresh=after_frame is None and not include_overlay, contains=contains
            )
            if hit:
                if after_frame is not None:
                    self.ctx.emit(
                        {
                            "type": "metric",
                            "details": {
                                "transition_unchanged_captures": unchanged,
                                "transition_ocr_misses": misses,
                                "transition_video_frame": current.video_frames,
                                "transition_wait_ms": round((time.monotonic() - started) * 1000),
                            },
                        }
                    )
                return hit
            misses += 1
            if after_frame is not None:
                from cloud_nte.game.common.account_guard import (
                    NOTICE_REGION,
                    stop_if_account_in_use,
                )

                await stop_if_account_in_use(self, await self.texts(NOTICE_REGION))
            await asyncio.sleep(0.6)
        raise TaskError(
            "game_page_not_recognized",
            "未识别到预期的游戏页面或按钮，已停止该步骤",
            details={
                "expected_text": labels,
                "region": region,
                "timeout_seconds": timeout,
                "focus": await focus_details(self),
                "ocr_misses": misses,
                "unchanged_captures": unchanged,
            },
        )

    async def tap(
        self,
        x: float,
        y: float,
        *,
        settle=0.8,
        button="left",
        hover_settle=None,
        press_ms=None,
        focus_game=True,
        checked=False,
    ):
        if not 0 <= x <= 1 or not 0 <= y <= 1:
            raise ValueError("Input lies outside game frame")
        if button not in {"left", "right", "middle"}:
            raise ValueError("Unsupported mouse button")
        if not checked:
            await self.checkpoint()
        if focus_game:
            await ensure_game_focus(self)
        if hover_settle is None:
            hover_settle = 0.30 if low_cpu(self) else 0.25
        if press_ms is None:
            press_ms = 150 if low_cpu(self) else 140
        bounds = await self.browser.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见，已停止输入")
        px, py = bounds["x"] + x * bounds["width"], bounds["y"] + y * bounds["height"]
        last = getattr(self, "_mouse_point", None)
        if last is not None and math.dist(last, (px, py)) <= 2:
            dx = 4 if px + 4 < bounds["x"] + bounds["width"] else -4
            await self.browser.page.mouse.move(px + dx, py)
            await asyncio.sleep(0.04)
        await self.browser.page.mouse.move(px, py)
        self._mouse_point = (px, py)
        # Allow the cloud-side cursor to reach the target before button-down.
        await asyncio.sleep(hover_settle)
        await self.browser.page.mouse.click(px, py, delay=press_ms, button=button)
        self.current = None
        await asyncio.sleep(settle)

    async def click_text(
        self,
        labels: str | list[str],
        region: Region = FULL,
        *,
        timeout=20,
        contains=False,
        settle=0.8,
    ):
        hit = await self.wait_text(labels, region, timeout=timeout, contains=contains)
        await self.tap(hit.x, hit.y, settle=settle)
        return hit

    async def drag(self, start, end, *, settle=0.8):
        await self.checkpoint()
        if any(not 0 <= value <= 1 for point in (start, end) for value in point):
            raise ValueError("Drag outside video frame")
        bounds = await self.browser.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见")
        mouse = self.browser.page.mouse
        await mouse.move(
            bounds["x"] + bounds["width"] * start[0], bounds["y"] + bounds["height"] * start[1]
        )
        await mouse.down()
        try:
            for index in range(1, 17):
                t = index / 16
                await mouse.move(
                    bounds["x"] + bounds["width"] * (start[0] + (end[0] - start[0]) * t),
                    bounds["y"] + bounds["height"] * (start[1] + (end[1] - start[1]) * t),
                )
                await asyncio.sleep(0.03)
            # Stop before releasing so the in-game list does not keep coasting
            # while OCR coordinates are being read.
            await asyncio.sleep(0.3)
        finally:
            await mouse.up()
        self._mouse_point = (
            bounds["x"] + bounds["width"] * end[0],
            bounds["y"] + bounds["height"] * end[1],
        )
        self.current = None
        await asyncio.sleep(settle)

    async def press(self, key: str, *, settle=0.8, delay=None):
        await self.checkpoint()
        await ensure_game_focus(self)
        if delay is None:
            delay = 140 if low_cpu(self) else 120
        await self.browser.page.keyboard.press(key, delay=delay)
        self.current = None
        await asyncio.sleep(settle)

    async def scroll(
        self,
        dy: float,
        x=0.82,
        y=0.65,
        *,
        settle=0.7,
        hover_settle=None,
        notch_interval=None,
    ):
        await self.checkpoint()
        await ensure_game_focus(self)
        if hover_settle is None:
            hover_settle = 0.20 if low_cpu(self) else 0.15
        if notch_interval is None:
            notch_interval = 0.12 if low_cpu(self) else 0.10
        bounds = await self.browser.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见")
        self._mouse_point = (bounds["x"] + x * bounds["width"], bounds["y"] + y * bounds["height"])
        await self.browser.page.mouse.move(*self._mouse_point)
        if hover_settle:
            await asyncio.sleep(hover_settle)
        # Welink reduces each wheel event to one notch regardless of delta size.
        # Send bounded discrete notches, allowing each to reach the cloud host.
        for _ in range(min(12, max(1, math.ceil(abs(dy) / 120)))):
            await self.browser.page.mouse.wheel(0, 120 if dy > 0 else -120)
            await asyncio.sleep(notch_interval)
        self.current = None
        await asyncio.sleep(settle)

    async def map_ready(self) -> bool:
        from cloud_nte.orchestration.tasks import map_hotkeys_ready, map_hud_ready

        top = {"texts": [hit.text for hit in await self.texts((2 / 3, 0, 1 / 3, 1 / 6))]}
        if not map_hotkeys_ready(top):
            return False
        bottom = await self.texts((1 / 3, 0.9, 1 / 3, 0.08))
        return map_hud_ready(top, {"texts": [hit.text for hit in bottom]})

    async def wait_map(self, timeout=90, *, exit_dialog=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.current = None
            if exit_dialog is not None and await exit_dialog.observe(self):
                await asyncio.sleep(0.5)
                continue
            if await self.map_ready():
                return
            hint = await self.find("点击空白区域关闭", REWARD_CLOSE_REGION)
            if hint:
                title = await self.find(REWARD_TITLES, REWARD_TITLE_REGION)
                if title:
                    await self._close_reward_popup(title, hint)
                    if exit_dialog is not None and await exit_dialog.observe(self):
                        continue
                    if await self.map_ready():
                        return
                    continue
            await asyncio.sleep(1)
        raise TaskError("map_not_ready", "等待地图超时，已停止后续操作")

    async def ensure_map(self, *, reuse_map=False):
        from cloud_nte.game.common.screen_recovery import close_known_dialog

        last_screen, repetitions = None, 0
        for attempt in range(6):
            if reuse_map and attempt == 0 and self.current is not None:
                previous = self.current
                fresh = await self.frame(fresh=True)
                fresh.reuse_regions(previous)
                self.ctx.emit(
                    {
                        "type": "metric",
                        "details": {
                            "handoff_reused_ocr_regions": len(fresh.regions),
                            "handoff_previous_video_frame": previous.video_frames,
                            "handoff_current_video_frame": fresh.video_frames,
                            "handoff_capture_gap_ms": round(
                                (fresh.captured_at - previous.captured_at) * 1000
                            ),
                        },
                    }
                )
            else:
                self.current = None
            # Some cloud-game dialogs ignore Escape. Their explicit cancel
            # action takes priority over the world HUD visible underneath.
            screen = await close_known_dialog(self)
            if screen:
                repetitions = repetitions + 1 if screen == last_screen else 1
                last_screen = screen
                if repetitions >= 2:
                    break
                continue
            if await self.map_ready():
                return
            guide = await self.find("探索指南", GUIDE_TITLE, score=0.9)
            close = await self.find(["×", "X", "x"], GUIDE_CLOSE, score=0.6) if guide else None
            if close:
                await self.tap(close.x, close.y, settle=0.5)
            elif await self.dismiss_reward(fresh=False):
                continue
            else:
                await self.press("Escape")
            # Read the transition before another Escape can reopen the phone.
            for _ in range(3 if guide else 2):
                self.current = None
                if await self.map_ready():
                    return
                await asyncio.sleep(0.3)
        await self.capture_evidence("map_not_ready", required=True)
        raise TaskError("map_not_ready", "无法返回大世界主界面，已停止该步骤")

    async def phone(self):
        # Developer parking and prior steps may already have opened the phone.
        # Reuse a verified menu instead of closing it and sending another Esc.
        if await self.find("环期赏令", (0.7, 0.2, 0.28, 0.5), fresh=True, score=0.9):
            return
        await self.ensure_map()
        await self.press("Escape")
        await self.wait_text("环期赏令", (0.7, 0.2, 0.28, 0.5))

    async def guide(self, page: str):
        # These anchors were collected from this project's official browser frames.
        # Confirm the guide title before using its icon-only sidebar.
        anchors = {"progress": 0.18, "activity": 0.305, "cultivation": 0.435, "domains": 0.564}
        if page not in anchors:
            raise ValueError("Unknown guide page")
        guide_open = await self.find("探索指南", GUIDE_TITLE, fresh=True)
        if (
            guide_open
            and page == "domains"
            and await self.find(["经验及甲硬币", "异象巡礼"], GUIDE_DOMAIN_TABS)
        ):
            return
        if not guide_open:
            await self.ensure_map()
            await self.press("F1", settle=0.35 if page == "domains" else 0.8)
            await self.wait_text("探索指南", GUIDE_TITLE)
        await self.tap(0.055, anchors[page], settle=0.35 if page == "domains" else 0.8)
        expected = {
            "progress": "阶段奖励",
            "activity": "活跃度",
            "cultivation": ["培养目标", "培养所需材料", "设置培养目标"],
            "domains": ["经验及甲硬币", "异象巡礼"],
        }
        if page == "domains":
            # The guide can still show activity after the sidebar tap. As in
            # the rail guide, require two advancing frames before reselecting.
            previous_frame = None
            for attempt in range(3):
                if attempt:
                    await asyncio.sleep(0.6)
                if await self.find(expected[page], GUIDE_DOMAIN_TABS, fresh=True, contains=True):
                    return
                frame = self.current
                if (
                    frame.stale
                    or frame.video_frames is None
                    or not await self.find("探索指南", GUIDE_TITLE, score=0.9)
                    or not await self.find("活跃度", GUIDE_ACTIVITY, score=0.85)
                ):
                    previous_frame = None
                    continue
                if previous_frame is not None and frame.video_frames > previous_frame:
                    self.ctx.log("探索指南仍在活跃度页，重新选择副本页")
                    await self.tap(0.055, anchors[page], settle=0.35)
                    break
                previous_frame = frame.video_frames
            await self.wait_text(expected[page], GUIDE_DOMAIN_TABS, contains=True)
        else:
            await self.wait_text(expected[page], contains=True)

    async def capture_evidence(
        self, label: str, *, fresh=True, required=False, frame: GameFrame | None = None
    ) -> str | None:
        diagnostics = getattr(self.ctx, "diagnostics", None)
        if not required and diagnostics is not None and not diagnostics.get("screenshots", False):
            return None
        if not self.ctx.artifact_dir:
            return None
        if not re.fullmatch(r"[a-z0-9_]{1,60}", label):
            raise ValueError("Invalid evidence label")
        if frame is None:
            frame = (
                self.current
                if not fresh and self.current is not None
                else await self.frame(fresh=True)
            )
        filename = f"{self.ctx.run_id}_{label}.png"
        (self.ctx.artifact_dir / filename).write_bytes(
            ensure_png_bytes(frame.data, getattr(frame, "pixels", None))
        )
        self.evidence[label] = filename
        if on_evidence := getattr(self.ctx, "on_evidence", None):
            on_evidence(filename)
        return filename

    async def dismiss_reward(self, *, fresh=True) -> bool:
        title = await self.find(REWARD_TITLES, REWARD_TITLE_REGION, contains=True, fresh=fresh)
        if not title:
            return await self.dismiss_mining_pass()
        hint = await self.find("点击空白区域关闭", REWARD_CLOSE_REGION, contains=True)
        await self._close_reward_popup(title, hint)
        return True

    async def _close_reward_popup(self, title: TextHit, hint: TextHit | None):
        heading = normalized_text(title.text)
        label = next(label for label in REWARD_TITLES if label in heading)
        # A preview underneath can mention the same words in a longer sentence.
        partial = heading != label
        actions = []
        for attempt, x in enumerate((0.36, None, 0.64), start=1):
            # The footer is an instruction. Click clear space beside and above it.
            # If the first tap was ignored, try Escape before the opposite side.
            if attempt == 3:
                hint = await self.find("点击空白区域关闭", REWARD_CLOSE_REGION, contains=True)
            if hint is not None and x is not None:
                action = "点击左下空白处" if attempt == 1 else "点击右下空白处"
                await self.tap(x, hint.y - 0.06 if attempt == 1 else hint.y, settle=0.45)
            else:
                action = "按 Escape"
                await self.press("Escape", settle=0.45)
            actions.append(action)
            self.ctx.log(f"「{label}」弹窗第 {attempt} 次关闭尝试，{action}")
            for delay in (0, 0.85):
                if delay:
                    await asyncio.sleep(delay)
                if not await self.find(label, REWARD_TITLE_REGION, contains=partial, fresh=True):
                    await asyncio.sleep(0.20)
                    if not await self.find(
                        label, REWARD_TITLE_REGION, contains=partial, fresh=True
                    ):
                        self.ctx.log(f"已确认「{label}」弹窗关闭，继续当前任务")
                        return
        raise TaskError(
            "reward_popup_not_closed",
            "奖励弹窗仍未关闭，已停止该步骤",
            details={"reward_title": label, "close_actions": actions},
        )

    async def dismiss_mining_pass(self) -> bool:
        """Confirm only the observed mining-permit login overlay, then resume."""
        # On the 4:3 login screen the title is centered at 22% of the height.
        title_region, hint_region = (0.32, 0.07, 0.36, 0.20), (0.3, 0.85, 0.4, 0.1)
        if not await self.find("异晶开采凭证", title_region, score=0.9):
            return False
        claim = await self.find("点击领取今日奖励", hint_region, score=0.9)
        if not claim:
            return False
        self.ctx.log("检测到采矿通行证登录弹窗，确认后继续原任务")
        for _ in range(2):
            # Repeating input is allowed only while both original anchors remain.
            if claim:
                await self.tap(claim.x, claim.y, settle=1.5)
            for _ in range(4):
                if not await self.find("异晶开采凭证", title_region, fresh=True, score=0.9):
                    self.ctx.log("采矿通行证弹窗已关闭，继续原任务")
                    return True
                claim = await self.find("点击领取今日奖励", hint_region, score=0.9)
                await asyncio.sleep(0.3)
        raise TaskError("mining_pass_not_closed", "采矿通行证弹窗确认后仍未关闭，已停止重复点击")
