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

CAPTURE = """() => {
 const video=document.querySelector('#gameVideo video');
 if(!video || video.readyState<2 || !video.videoWidth) return null;
 let state=window.__cloudNteViewerCapture;
 if(!state || state.video!==video){
   const canvas=document.createElement('canvas');
   state=window.__cloudNteViewerCapture={video,canvas,ctx:canvas.getContext('2d'),time:-1};
 }
 if(state.time===video.currentTime) return null;
 const width=Math.min(960,video.videoWidth);
 const height=Math.round(width*video.videoHeight/video.videoWidth);
 if(state.canvas.width!==width || state.canvas.height!==height){
   state.canvas.width=width;state.canvas.height=height;
 }
 state.ctx.drawImage(video,0,0,width,height);
 const data=state.canvas.toDataURL('image/jpeg',.7).split(',')[1];
 state.time=video.currentTime;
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
        from cloud_nte.game.agent.providers import PROVIDER_PRESETS, probe_provider

        kind = event["type"]
        store, ctl = self.profile_store, self.control
        profile_id = event.get("id")
        if kind == "agent_profile_models":
            from cloud_nte.game.agent.catalog import discover_models

            return await discover_models(store.discovery_profile(event.get("profile")))
        if kind != "agent_profiles_list":
            ctl.require_idle()
            if kind == "agent_profile_probe":
                profile = (
                    store.draft(event["profile"]) if "profile" in event else store.get(profile_id)
                )
                return await probe_provider(profile)
            if kind == "agent_profile_save":
                ctl.agent_provider = store.save(event.get("profile"))
            elif kind == "agent_profile_delete":
                store.delete(profile_id)
                if getattr(ctl.agent_provider, "id", None) == profile_id:
                    ctl.agent_provider = None
            elif kind == "agent_profile_select":
                ctl.agent_provider = store.select(profile_id)
            ctl.notify()
        return dict(
            profiles=store.public(),
            presets=PROVIDER_PRESETS,
            selected=getattr(ctl.agent_provider, "id", ""),
        )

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

    async def wait_frame(self, sequence):
        if not self.closed and (not self.frame or self.capture_count == sequence):
            try:
                async with asyncio.timeout(1):
                    await self.frame_ready.wait()
            except TimeoutError:
                return False
        return not self.closed and self.frame is not None and self.capture_count != sequence

    async def capture(self):
        while True:
            started = time.monotonic()
            if started - self.last_request < 5:
                try:
                    async with asyncio.timeout(2):
                        data = await self.browser.page.evaluate(CAPTURE)
                    if data:
                        frame = (base64.b64decode(data), time.monotonic())
                        with self.frames_changed:
                            self.frame = frame
                            self.capture_count += 1
                            self.frames_changed.notify_all()
                        self.frame_ready.set()
                        self.frame_ready.clear()
                        self.capture_ms += (time.monotonic() - started) * 1000
                except Exception:
                    # A preview failure never takes over or interrupts game input.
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
