"""Local, receive-only game preview. There is no route for forwarding user input."""

import asyncio
import base64
import json
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cloud_nte.browser import BrowserSession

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

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>云游戏诊断 · 只读观看</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0d1018;color:#e8eaf1;
font:15px system-ui,"Microsoft YaHei",sans-serif;height:100vh;display:flex;flex-direction:column}
header{padding:12px 20px;display:flex;align-items:center;justify-content:space-between;gap:16px}
strong{font-size:16px}#status{color:#93dfb3}main{min-height:0;flex:1;display:flex;flex-direction:column}
img{flex:1;min-height:0;width:100%;object-fit:contain;user-select:none;pointer-events:none}
aside{margin:4px 16px 0;padding:8px 12px;background:#171d28;border-radius:6px}
ol{margin:6px 0 0;padding:0;list-style:none;height:clamp(65px,15vh,140px);overflow:auto}
li{font-size:13px;line-height:1.45}time{color:#a8b7c9;margin-right:10px;font-variant-numeric:tabular-nums}
footer{padding:10px 20px;color:#a5adbf;font-size:13px;text-align:center}
</style>
<header><strong>云游戏诊断</strong><span id="status">等待游戏画面</span></header>
<main><img id="picture" draggable="false" alt="游戏实时画面"><aside><strong>执行日志</strong>
<ol id="events" aria-label="执行日志"></ol></aside></main>
<footer>只读观看 · 鼠标、键盘和滚轮不会传给游戏</footer>
<script>
let previous=null;
async function refresh(){
 try{
  const response=await fetch('frame.jpg',{cache:'no-store'});
  if(response.ok){
   const next=URL.createObjectURL(await response.blob());
   picture.src=next;if(previous)URL.revokeObjectURL(previous);previous=next;
   statusText(Number(response.headers.get('X-Frame-Age'))<3?'只读观看 · 实时':'画面暂未更新');
  }else statusText('等待游戏画面');
 }catch{statusText('观看连接已断开');}
 setTimeout(refresh,125);
}
function statusText(text){document.getElementById('status').textContent=text;}
refresh();
let cursor=0;
async function logs(){
 try{
  const response=await fetch('events.json',{cache:'no-store'});
  if(response.ok){
   const list=document.getElementById('events'), bottom=list.scrollTop+list.clientHeight>=list.scrollHeight-6;
   for(const item of await response.json()){
    if(item.id<=cursor)continue;
    const line=document.createElement('li'),clock=document.createElement('time');
    clock.textContent=item.time;line.append(clock,document.createTextNode(item.message));list.append(line);cursor=item.id;
   }
   while(list.children.length>100)list.firstChild.remove();
   if(bottom)list.scrollTop=list.scrollHeight;
  }
 }catch{}
 setTimeout(logs,500);
}
logs();
</script></html>"""


class InspectionViewer:
    def __init__(self, browser, output, *, enabled=True):
        self.browser, self.output, self.enabled = browser, output, enabled
        self.frame = None
        self.last_request = 0.0
        self.capture_count = 0
        self.capture_ms = 0.0
        self.server = self.thread = self.task = self.window = None
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.url = None
        self.events = deque(maxlen=100)
        self.event_lock = threading.Lock()
        self.event_id = 0

    def log(self, message):
        if not self.enabled or not isinstance(message, str) or not message:
            return
        with self.event_lock:
            self.event_id += 1
            self.events.append({"id": self.event_id, "time": time.strftime("%H:%M:%S"),
                                "message": message[:320]})

    def start_server(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == owner.prefix:
                    data, content_type = PAGE.encode("utf-8"), "text/html; charset=utf-8"
                elif self.path == owner.prefix + "events.json":
                    with owner.event_lock:
                        data = json.dumps(list(owner.events), ensure_ascii=False).encode("utf-8")
                    content_type = "application/json; charset=utf-8"
                elif self.path == owner.prefix + "frame.jpg":
                    owner.last_request = time.monotonic()
                    frame = owner.frame
                    if frame is None:
                        self.send_error(503, "Waiting for game video")
                        return
                    data, captured_at = frame
                    content_type = "image/jpeg"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if content_type == "image/jpeg":
                    self.send_header("X-Frame-Age", str(time.monotonic()-captured_at))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}{self.prefix}"

    async def __aenter__(self):
        if not self.enabled:
            return self
        try:
            self.start_server()
            # A separate profile has no game login and cannot forward inputs.
            self.window = BrowserSession(self.browser.chrome, self.output / "viewer-profile",
                                         headless=False, viewport={"width": 1280, "height": 720})
            await self.window.__aenter__()
            await self.window.page.goto(self.url, wait_until="domcontentloaded")
            self.task = asyncio.create_task(self.capture(), name="inspection-view-only")
            (self.output / "viewer.json").write_text(
                json.dumps({"url": self.url, "read_only": True}), encoding="utf-8")
            print(json.dumps({"viewer": self.url, "read_only": True}), flush=True)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def capture(self):
        while True:
            started = time.monotonic()
            if started-self.last_request < 5:
                try:
                    async with asyncio.timeout(2):
                        data = await self.browser.page.evaluate(CAPTURE)
                    if data:
                        self.frame = (base64.b64decode(data), time.monotonic())
                        self.capture_count += 1
                        self.capture_ms += (time.monotonic()-started)*1000
                except Exception:
                    # A preview failure never takes over or interrupts game input.
                    pass
            # Only the latest frame is kept; slow viewers never build a queue.
            await asyncio.sleep(max(.025, .125-(time.monotonic()-started)))

    async def __aexit__(self, *_):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.server:
            await asyncio.to_thread(self.server.shutdown)
            self.server.server_close()
            self.thread.join(timeout=2)
        if self.window:
            await self.window.__aexit__(None, None, None)
        if self.enabled:
            print(json.dumps({"viewer_frames": self.capture_count,
                "viewer_capture_mean_ms": round(self.capture_ms/max(1, self.capture_count), 2)}),
                flush=True)
