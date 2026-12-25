"""Local latest-frame preview with optional control in the inspection window."""

import asyncio
import base64
import json
import secrets
import threading
import time
from collections import deque
from pathlib import Path

from cloud_nte.game.inspection.control import InspectionControl
from cloud_nte.game.inspection.server import InspectionServer
from cloud_nte.runtime.browser import BrowserSession

# Allow sparse video updates, but never treat a responsive DOM alone as
# evidence that the decoder is still delivering frames.
MAX_FRAME_GAP = 3.0
MAX_PROBE_AGE = 0.75

CAPTURE = """() => {
 const video=document.querySelector('#gameVideo video');
 if(!video || video.readyState<2 || !video.videoWidth || !video.videoHeight ||
    video.paused || video.ended || video.error || video.seeking) return null;
 const stream=video.srcObject;
 if(stream?.getVideoTracks && (!stream.active || !stream.getVideoTracks().some(
    track=>track.readyState==='live' && track.enabled && !track.muted))) return null;
 // A media clock can continue to run during a video freeze (e.g. audio
 // is still playing). Prefer presented frames to playback time in Chromium.
 const quality=video.getVideoPlaybackQuality?.();
 const frame=quality ? quality.totalVideoFrames-quality.droppedVideoFrames :
    (video.webkitDecodedFrameCount ?? video.currentTime);
 if(!Number.isFinite(frame)) return null;
 let state=window.__cloudNteViewerCapture;
 if(!state || state.video!==video || state.stream!==stream){
   const canvas=document.createElement('canvas');
   state=window.__cloudNteViewerCapture={video,stream,canvas,ctx:canvas.getContext('2d')};
 }
 if(state.frame===frame) return '';
 const width=Math.min(960,video.videoWidth);
 const height=Math.round(width*video.videoHeight/video.videoWidth);
 if(state.canvas.width!==width || state.canvas.height!==height){
   state.canvas.width=width;state.canvas.height=height;
 }
 state.ctx.drawImage(video,0,0,width,height);
 const data=state.canvas.toDataURL('image/jpeg',.7).split(',')[1];
 if(!data) return null;
 state.frame=frame;
 return data;
}"""


class InspectionViewer:
    def __init__(
        self, browser, output, *, enabled=True, control=False, open_window=True, web_origin=None
    ):
        self.browser, self.output, self.enabled = browser, output, enabled
        self.control = InspectionControl(browser) if control else None
        self.open_window = open_window
        self.web_origin = web_origin
        self.deadline = None
        self.frames_changed = threading.Condition()
        self.closed = False
        self.frame = None
        self.last_video_alive = 0.0
        self.last_request = 0.0
        self.capture_count = 0
        self.capture_ms = 0.0
        self.server = self.task = self.window = None
        self.loop = None
        self.frame_ready = asyncio.Event()
        self.prefix = f"/ro/{secrets.token_urlsafe(24)}/"
        self.control_prefix = f"/c/{secrets.token_urlsafe(24)}/" if control else None
        self.url = self.readonly_url = self.console_url = self.control_url = None
        self.events = deque(maxlen=100)
        self.event_id = 0
        self.offer = self.game = self.source = None

    def mark_offer(self, offer):
        self.offer = offer
        if self.server:
            self.server.notify()

    def log(self, message, level="info"):
        if not self.enabled or not isinstance(message, str) or not message:
            return
        self.event_id += 1
        if level == "info" and any(term in message for term in ("失败", "错误", "异常")):
            level = "error"
        self.events.append(
            {
                "id": self.event_id,
                "time": time.strftime("%H:%M:%S"),
                "level": level,
                "message": message[:320],
            }
        )
        if self.server:
            self.loop.call_soon_threadsafe(self.server.notify)

    def configure_agent(self, source):
        if source not in ("settings", "env", "off"):
            raise ValueError("无效的 Agent 配置来源")
        self.control.agent_provider = None if source == "off" else self.profile_store.get(source)

    async def agent_profiles(self, event):
        from cloud_nte.game.agent.profile_actions import profile_action

        return await profile_action(self.profile_store, event, control=self.control)

    def start_server(self):
        self.loop = asyncio.get_running_loop()
        if self.control:
            from cloud_nte.game.agent.providers import AgentProfileStore

            self.profile_store = AgentProfileStore(Path(self.output).parent)
            if self.profile_store.selected:
                self.control.agent_provider = self.profile_store.get(self.profile_store.selected)
        gateway = InspectionServer(self)
        origin = gateway.start()
        self.server = gateway
        origin = self.web_origin or origin
        self.url = self.readonly_url = origin + self.prefix
        if self.control:
            self.control_url = self.console_url = origin + self.control_prefix

    async def __aenter__(self):
        if not self.enabled:
            return self
        try:
            self.start_server()
            self.task = asyncio.create_task(self.capture(), name="inspection-preview")
            if self.open_window:
                self.window = BrowserSession(
                    self.browser.chrome,
                    self.output / "viewer-profile",
                    headless=False,
                    viewport={"width": 1280, "height": 720},
                )
                await self.window.__aenter__()
                await self.window.page.goto(
                    self.console_url or self.readonly_url, wait_until="domcontentloaded"
                )
            meta = dict(
                console_url=self.console_url,
                readonly_url=self.readonly_url,
                url=self.url,
                control_url=self.control_url,
                read_only=True,
                control_window=bool(self.control and self.window),
            )
            (self.output / "viewer.json").write_text(json.dumps(meta), encoding="utf-8")
            if not self.web_origin:
                print(json.dumps({"viewer": self.url, **meta}), flush=True)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    @property
    def video_alive(self):
        now = time.monotonic()
        return (
            not self.closed
            and self.frame is not None
            and now - self.frame[1] < MAX_FRAME_GAP
            and self.last_video_alive > 0
            and now - self.last_video_alive < MAX_PROBE_AGE
        )

    async def wait_frame(self, sequence, *, timeout=1):
        if not self.closed and (not self.frame or self.capture_count == sequence):
            try:
                async with asyncio.timeout(timeout):
                    await self.frame_ready.wait()
            except TimeoutError:
                return False
        return not self.closed and self.frame is not None and self.capture_count != sequence

    async def capture(self):
        next_editor_check = 0.0
        while True:
            started = time.monotonic()
            if started - self.last_request < 5:
                try:
                    async with asyncio.timeout(2):
                        data = await self.browser.page.evaluate(CAPTURE)
                    if isinstance(data, str) and data:
                        frame = (base64.b64decode(data, validate=True), started)
                        with self.frames_changed:
                            self.frame = frame
                            self.capture_count += 1
                            self.frames_changed.notify_all()
                        self.frame_ready.set()
                        self.frame_ready.clear()
                        self.capture_ms += (time.monotonic() - started) * 1000
                        self.last_video_alive = started
                    elif data == "" and self.frame and started - self.frame[1] < MAX_FRAME_GAP:
                        self.last_video_alive = started
                    else:
                        self.last_video_alive = 0.0
                except Exception:
                    self.last_video_alive = 0.0
                try:
                    if self.control and self.control.ready and started >= next_editor_check:
                        # DOM changes (e.g. the cloud text editor) need not
                        # advance video.currentTime. Never composite page text.
                        next_editor_check = started + 0.25
                        async with asyncio.timeout(0.5):
                            await self.control.refresh_editor()
                except Exception:
                    # An editor probe is independent of video health.
                    pass
            # Only the latest frame is kept; slow viewers never build a queue.
            await asyncio.sleep(
                max(
                    0.002,
                    (1 / 24 if started - self.last_request < 5 else 0.125)
                    - (time.monotonic() - started),
                )
            )

    async def __aexit__(self, *_):
        with self.frames_changed:
            self.closed = True
            self.frames_changed.notify_all()
        self.frame_ready.set()
        if self.control:
            await self.control.stop()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.server:
            await self.server.close()
        if self.window:
            await self.window.__aexit__(None, None, None)
        if self.enabled:
            print(
                json.dumps(
                    {
                        "viewer_frames": self.capture_count,
                        "viewer_capture_mean_ms": round(
                            self.capture_ms / max(1, self.capture_count), 2
                        ),
                    }
                ),
                flush=True,
            )
