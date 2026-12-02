"""Record only the verified game's video track to an atomic WebM download."""

import asyncio
import base64
from contextlib import suppress
from pathlib import Path

START = """() => {
    const video = document.querySelector('#gameVideo video');
    if (!video || video.readyState < 2 || !window.MediaRecorder) return null;
    const source = video.srcObject?.getVideoTracks?.()[0] || video.captureStream?.().getVideoTracks()[0];
    const mimeType = ['video/webm;codecs=vp8', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t));
    if (!source || !mimeType) return null;
    const track = source.clone();
    try {
        const recorder = new MediaRecorder(new MediaStream([track]), {mimeType, videoBitsPerSecond: 1500000});
        const s = {recorder, chunks: [], bytes: 0, failed: false};
        s.stopped = new Promise(resolve => { recorder.onstop = resolve; });
        recorder.ondataavailable = e => {
            if (s.failed || !e.data.size) return;
            s.bytes += e.data.size;
            if (s.bytes > 8 * 1024 * 1024) {
                s.failed = true;
                if (recorder.state !== 'inactive') recorder.stop();
            } else s.chunks.push(e.data);
        };
        recorder.onerror = () => { s.failed = true; };
        s.stop = async () => {
            if (recorder.state !== 'inactive') recorder.stop();
            await s.stopped;
            track.stop();
        };
        recorder.start(1000);
        return s;
    } catch (error) {
        track.stop();
        throw error;
    }
}"""

DRAIN = """async s => {
    if (s.failed) throw Error('Recording unavailable');
    const blobs = s.chunks.splice(0);
    s.bytes = 0;
    const data = await Promise.all(blobs.map(blob => new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
    })));
    return {data, inactive: s.recorder.state === 'inactive'};
}"""


class GameRecording:
    def __init__(self, path: Path, expected_uid: str):
        self.path = path
        self.expected_uid = expected_uid
        self.done = asyncio.Event()
        self.task = None
        self.status = "no_stream"

    async def start(self, site):
        if self.task is not None or self.done.is_set():
            return
        try:
            async with asyncio.timeout(3):
                if await site.identity() != self.expected_uid:
                    return
                handle = await site.page.evaluate_handle(START)
                if not await handle.evaluate("s => !!s"):
                    await handle.dispose()
                    self.status = "unavailable"
                    return
            self.task = asyncio.create_task(self._write(handle))
        except Exception:
            self.status = "unavailable"

    async def _write(self, handle):
        pending = self.path.with_suffix(".webm.part")
        owns_pending = False

        async def drain(output):
            batch = await handle.evaluate(DRAIN)
            for data in batch["data"]:
                output.write(base64.b64decode(data))
            if batch["data"]:
                output.flush()
            return batch["inactive"]

        try:
            with pending.open("xb") as output:
                owns_pending = True
                while not self.done.is_set():
                    if await drain(output):
                        break
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.done.wait(), 1)
                await handle.evaluate("s => s.stop()")
                await drain(output)
                if not output.tell():
                    raise ValueError("Empty game recording")
            pending.replace(self.path)
            self.status = "saved"
        except (Exception, asyncio.CancelledError):
            self.status = "unavailable"
        finally:
            if owns_pending:
                with suppress(OSError):
                    pending.unlink(missing_ok=True)
            with suppress(Exception):
                async with asyncio.timeout(1):
                    await handle.evaluate("s => s.stop()")
                    await handle.dispose()

    async def stop(self):
        self.done.set()
        if self.task is not None:
            try:
                # An outer task cancellation can still finish the flush from the
                # worker's finally block before its browser is closed.
                await asyncio.wait_for(asyncio.shield(self.task), 5)
            except TimeoutError:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
