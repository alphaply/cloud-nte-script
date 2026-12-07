"""Share the most recent compositor frame between viewers of one worker."""

import asyncio
import base64
import queue
import time
import uuid


async def serve_frames(browser, requests, replies, *, low_cpu=False):
    session = None
    fresh = asyncio.Event()
    latest = None
    width, height, quality, frame_step = (960, 540, 60, 10) if low_cpu else (1280, 720, 70, 6)
    replies.cancel_join_thread()

    async def open_stream():
        nonlocal session
        channel = session = await browser.context.new_cdp_session(browser.page)

        async def on_frame(event):
            nonlocal latest
            try:
                await channel.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
            except Exception:
                return
            if channel is session:
                latest = event["data"]
                fresh.set()

        channel.on("Page.screencastFrame", on_frame)
        try:
            await channel.send("Page.startScreencast", {"format": "jpeg", "quality": quality,
                               "maxWidth": width, "maxHeight": height, "everyNthFrame": frame_step})
        except BaseException:
            session = None
            await channel.detach()
            raise
        return channel

    try:
        while True:
            try:
                token = await asyncio.to_thread(requests.get, True, 1.)
            except queue.Empty:
                if session:
                    closing, session = session, None
                    await closing.detach()
                    latest = None
                    fresh.clear()
                continue
            data = None
            try:
                async with asyncio.timeout(1.5):
                    if session is None:
                        session = await open_stream()
                    if not latest:
                        try:
                            await asyncio.wait_for(fresh.wait(), .5)
                        except TimeoutError:
                            # Chrome can stop emitting compositor events in a static menu.
                            viewport = browser.frames.viewport
                            frame = await session.send("Page.captureScreenshot", {
                                "format": "jpeg", "quality": quality, "captureBeyondViewport": False,
                                "clip": {"x": 0, "y": 0, **viewport,
                                         "scale": min(1., width / viewport["width"], height / viewport["height"])},
                            })
                            latest = latest or frame["data"]
                    data = base64.b64decode(latest)
            except Exception:
                if session:
                    closing, session = session, None
                    await closing.detach()
                latest = None
                fresh.clear()
            try:
                replies.put_nowait((token, data))
            except queue.Full:
                pass
    finally:
        if session:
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
