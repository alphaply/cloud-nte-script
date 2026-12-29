"""Share the most recent on-demand frame between read-only viewers of one worker."""

import asyncio
import base64
import queue
import time
import uuid
from typing import NamedTuple

PREVIEW_VIDEO_CAPTURE = """async ({maxWidth, maxHeight, quality}) => {
    const video = document.querySelector('#gameVideo video');
    if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return null;
    const scale = Math.min(1, maxWidth / video.videoWidth, maxHeight / video.videoHeight);
    const width = Math.max(1, Math.round(video.videoWidth * scale));
    const height = Math.max(1, Math.round(video.videoHeight * scale));
    let state = window.__cloudNtePreviewCapture;
    if (!state) {
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        state = window.__cloudNtePreviewCapture = {
            canvas,
            ctx: canvas.getContext('2d', {willReadFrequently: false}),
        };
    } else if (state.canvas.width !== width || state.canvas.height !== height) {
        state.canvas.width = width;
        state.canvas.height = height;
    }
    try {
        const source = window.__cloudNteVideoSource ? await window.__cloudNteVideoSource(video, state) : video;
        state.ctx.drawImage(source, 0, 0, width, height);
        const url = state.canvas.toDataURL('image/jpeg', quality / 100);
        const comma = url.indexOf(',');
        return comma < 0 ? null : url.slice(comma + 1);
    } catch {
        return null;
    }
}"""


async def _capture_preview_bytes(browser, *, width: int, height: int, quality: int) -> bytes | None:
    """Capture a lightweight JPEG without Page.startScreencast (which can force 800x600 on headless Linux)."""
    page = browser.page
    if page is None:
        return None
    encoded = await page.evaluate(
        PREVIEW_VIDEO_CAPTURE,
        {"maxWidth": width, "maxHeight": height, "quality": quality},
    )
    if encoded:
        data = base64.b64decode(encoded)
        if data.startswith(b"\xff\xd8\xff"):
            return data
    return await page.screenshot(
        type="jpeg",
        quality=quality,
        timeout=2000,
        full_page=False,
        caret="initial",
        animations="allow",
        scale="css",
    )


def preview_capture_interval(low_cpu: bool) -> float:
    """Return the maximum preview cadence interval for the selected profile."""
    return .45 if low_cpu else .1


def preview_capture_limits(low_cpu: bool) -> tuple[int, int, int, float]:
    """Return preview dimensions and cadence for the selected runtime profile."""
    return (960, 540, 60, preview_capture_interval(low_cpu)) if low_cpu else (
        1280, 720, 70, preview_capture_interval(low_cpu)
    )


class PreviewFrame(NamedTuple):
    data: bytes
    captured_at: float


PREVIEW_TIMEOUT = 15


async def serve_frames(browser, requests, replies, *, low_cpu=False):
    latest = None
    next_capture_at = 0.0
    capture_failures = 0
    width, height, quality, min_interval = preview_capture_limits(low_cpu)
    replies.cancel_join_thread()

    while True:
        try:
            token = await asyncio.to_thread(requests.get, True, 1.0)
        except queue.Empty:
            continue
        now = time.monotonic()
        if now >= next_capture_at:
            try:
                async with asyncio.timeout(2.2):
                    data = await _capture_preview_bytes(
                        browser, width=width, height=height, quality=quality
                    )
                if data:
                    latest = PreviewFrame(data, time.monotonic())
                    next_capture_at = latest.captured_at + min_interval
                    capture_failures = 0
                else:
                    next_capture_at = now + min_interval
            except Exception:
                # Keep the last complete preview during a slow screenshot or
                # OCR-heavy browser turn. Exponential backoff prevents a
                # viewer retry from adding another capture to the same task.
                capture_failures += 1
                next_capture_at = now + min(.8, .2 * (2 ** min(capture_failures - 1, 2)))
        try:
            if latest and time.monotonic() - latest.captured_at > PREVIEW_TIMEOUT:
                latest = None
            replies.put_nowait((token, latest))
        except queue.Full:
            pass


async def read_frame(worker) -> PreviewFrame | None:
    requests, replies = worker["preview_channels"]
    token = uuid.uuid4().hex
    try:
        requests.put_nowait(token)
        deadline = time.monotonic() + 3
        while (remaining := deadline - time.monotonic()) > 0:
            received, data = await asyncio.to_thread(replies.get, True, remaining)
            if received == token:
                return data
    except (queue.Full, queue.Empty, EOFError, OSError, ValueError):
        pass
    return None


async def preview_frame(worker) -> PreviewFrame | None:
    # Concurrent viewers share a single outstanding pull, including during disconnects.
    pending = worker.get("preview_pending")
    if pending is None or pending.done():
        pending = asyncio.create_task(read_frame(worker))
        worker["preview_pending"] = pending
    return await asyncio.shield(pending)
