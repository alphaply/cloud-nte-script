"""Record only the verified game's video track to an atomic WebM download."""

import asyncio
import base64
import json
import time
from contextlib import suppress
from pathlib import Path

START = """auditInputs => {
    const video = document.querySelector('#gameVideo video');
    if (!video || video.readyState < 2 || !window.MediaRecorder) return null;
    const source = video.srcObject?.getVideoTracks?.()[0] || video.captureStream?.().getVideoTracks()[0];
    const mimeType = ['video/webm;codecs=vp8', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t));
    if (!source || !mimeType) return null;
    const track = source.clone();
    try {
        const recorder = new MediaRecorder(new MediaStream([track]), {mimeType, videoBitsPerSecond: 1500000});
        const s = {recorder, chunks: [], bytes: 0, failed: false, events: []};
        const types = ['keydown', 'keyup', 'mousedown', 'mouseup', 'mousemove', 'wheel'];
        const game = video.closest('#gameVideo');
        const input = e => {
            if (s.events.length === 4096) return;
            if ('code' in e) {
                if (e.target.closest?.('input, textarea, [contenteditable=true]')) return;
                s.events.push({type: e.type, at: performance.now(), key: e.code});
            } else if (game.contains(e.target) || game.contains(document.pointerLockElement)) {
                const rect = video.getBoundingClientRect();
                s.events.push({type: e.type, at: performance.now(), button: e.button,
                               x: (e.clientX - rect.left) / rect.width, y: (e.clientY - rect.top) / rect.height,
                               dx: e.movementX, dy: e.movementY, wheelX: e.deltaX, wheelY: e.deltaY});
            }
        };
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
            if (auditInputs) for (const type of types) window.removeEventListener(type, input, true);
            if (recorder.state !== 'inactive') recorder.stop();
            await s.stopped;
            track.stop();
        };
        recorder.start(1000);
        if (auditInputs) {
            s.events.push({type: 'clock', at: performance.now(), utc_epoch: Date.now() / 1000});
            for (const type of types) window.addEventListener(type, input, true);
        }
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
    return {data, events: s.events.splice(0), inactive: s.recorder.state === 'inactive'};
}"""


class GameRecording:
    def __init__(self, path: Path, expected_uid: str, *, audit_inputs: bool = False):
        self.path = path
        self.expected_uid = expected_uid
        self.done = asyncio.Event()
        self.task = None
        self.status = "no_stream"
        self.audit_inputs = audit_inputs
        self.official_frames = 0

    async def official_frame(self, page, selector, stage):
        """Collect an identified website panel for a local acceptance replay."""
        if not self.audit_inputs:
            return
        try:
            panel = page.locator(selector).first
            if not await panel.is_visible():
                return
            self.official_frames += 1
            frame = self.path.with_name(f"{self.path.stem}_official_{self.official_frames}.png")
            await panel.screenshot(path=str(frame), timeout=1800, mask=[
                page.locator(".uid-panel, input, .phone-panel, .nickname, .user-name"),
                page.get_by_text(self.expected_uid, exact=True),
            ])
            with self.path.with_suffix(".official.jsonl").open("a", encoding="utf-8") as timeline:
                timeline.write(json.dumps({"utc_epoch": time.time(), "stage": stage,
                                           "frame": frame.name}, ensure_ascii=False) + "\n")
        except Exception:
            # Website evidence is optional and must not change gift submission.
            return

    async def start(self, site):
        if self.task is not None or self.done.is_set():
            return
        try:
            async with asyncio.timeout(3):
                if await site.identity() != self.expected_uid:
                    return
                handle = await site.page.evaluate_handle(START, self.audit_inputs)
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
        timeline = None

        async def drain(output):
            nonlocal timeline
            batch = await handle.evaluate(DRAIN)
            for data in batch["data"]:
                output.write(base64.b64decode(data))
            if batch["data"]:
                output.flush()
            if timeline is not None and batch["events"]:
                try:
                    timeline.writelines(json.dumps(event) + "\n" for event in batch["events"])
                    timeline.flush()
                except OSError:
                    with suppress(OSError):
                        timeline.close()
                    timeline = None
            return batch["inactive"]

        try:
            with pending.open("xb") as output:
                owns_pending = True
                if self.audit_inputs:
                    with suppress(OSError):
                        timeline = self.path.with_suffix(".inputs.jsonl").open("x", encoding="utf-8")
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
            if owns_pending:
                # MediaRecorder writes independently decodable clusters. Keep
                # completed clusters when the stream ends before the final flush.
                with suppress(OSError):
                    with pending.open("rb") as fragment:
                        header = fragment.read(4)
                    if header == b"\x1a\x45\xdf\xa3" and pending.stat().st_size > 4:
                        pending.replace(self.path)
                        self.status = "interrupted"
        finally:
            if timeline is not None:
                with suppress(OSError):
                    timeline.write(json.dumps({"type": "recording_end", "utc_epoch": time.time(),
                                               "status": self.status}) + "\n")
                with suppress(OSError):
                    timeline.close()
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
