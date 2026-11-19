"""Pull one bounded JPEG from the worker without involving its event or input queues."""

import asyncio
import base64
import queue
import time
import uuid


async def serve_frames(browser, requests, replies):
    session = None
    next_frame = 0.
    replies.cancel_join_thread()
    try:
        while True:
            try:
                token = await asyncio.to_thread(requests.get, True, .5)
            except queue.Empty:
                continue
            await asyncio.sleep(max(0., next_frame - time.monotonic()))
            next_frame = time.monotonic() + .2
            data = None
            try:
                async with asyncio.timeout(2):
                    if session is None:
                        session = await browser.context.new_cdp_session(browser.page)
                    viewport = browser.frames.viewport
                    result = await session.send("Page.captureScreenshot", {
                        "format": "jpeg", "quality": 65, "captureBeyondViewport": False,
                        "clip": {"x": 0, "y": 0, **viewport, "scale": min(1., 1280 / viewport["width"])},
                    })
                    data = base64.b64decode(result["data"])
            except Exception:
                # A task can navigate or close its page during a read.
                pass
            try:
                replies.put_nowait((token, data))
            except queue.Full:
                pass
    finally:
        if session is not None:
            await session.detach()


async def read_frame(worker):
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


async def preview_frame(worker):
    # Concurrent viewers share a single outstanding pull, including during disconnects.
    pending = worker.get("preview_pending")
    if pending is None or pending.done():
        pending = asyncio.create_task(read_frame(worker))
        worker["preview_pending"] = pending
    return await asyncio.shield(pending)
