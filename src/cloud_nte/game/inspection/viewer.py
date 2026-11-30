"""Local latest-frame preview with optional control in the inspection window."""

import asyncio
import base64
import json
import os
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cloud_nte.game.inspection.control import InspectionControl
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
<main><mark id="offer" hidden style="position:fixed;z-index:2;transform:translate(-50%,-50%);border:2px solid #ffc35b;border-radius:8px;padding:4px;background:#251e10dd;color:white;pointer-events:none"></mark><img id="picture" draggable="false" alt="游戏实时画面"><aside><strong>执行日志</strong>
<ol id="events" aria-label="执行日志"></ol></aside></main>
<footer>只读观看 · 鼠标、键盘和滚轮不会传给游戏</footer>
<script>
let previous=null, sequence=0, lastFrame=0, displayed=0, measuredAt=performance.now(), fps=0;
async function refresh(){
 let delay=0;
 try{
  const response=await fetch('frame.jpg?after='+sequence,{cache:'no-store'});
  if(response.status===200){
   const next=URL.createObjectURL(await response.blob());
   picture.src=next;await picture.decode();
   if(previous)URL.revokeObjectURL(previous);previous=next;
   sequence=Number(response.headers.get('X-Frame-Id'));
   lastFrame=performance.now();displayed++;
   if(lastFrame-measuredAt>=1000){
    fps=Math.round(displayed*1000/(lastFrame-measuredAt));displayed=0;measuredAt=lastFrame;
   }
   statusText('实时 · '+fps+' 帧/秒');
  }else if(response.status===204){
   if(!sequence || performance.now()-lastFrame>1500)statusText(sequence?'画面暂未更新':'等待游戏画面');
  }else throw Error();
 }catch{statusText('观看连接已断开');delay=500;}
 setTimeout(refresh,delay);
}
function statusText(text){document.getElementById('status').textContent=text;}
refresh();
let cursor=0;
async function logs(){
 try{
  const response=await fetch('events.json',{cache:'no-store'});
  if(response.ok){
   const offer=await (await fetch('offer.json',{cache:'no-store'})).json();
   const mark=document.getElementById('offer'), rect=picture.getBoundingClientRect();
   mark.hidden=!offer || !picture.naturalWidth;
   if(!mark.hidden){
     const scale=Math.min(rect.width/picture.naturalWidth,rect.height/picture.naturalHeight);
     const w=picture.naturalWidth*scale,h=picture.naturalHeight*scale;
     mark.style.left=(rect.left+(rect.width-w)/2+w*offer.x)+'px';
     mark.style.top=(rect.top+(rect.height-h)/2+h*offer.y)+'px';
     mark.textContent=offer.label+' · '+offer.cost+' 体力（模拟）';
   }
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
    def __init__(self, browser, output, *, enabled=True, control=False, open_window=True):
        self.browser, self.output, self.enabled = browser, output, enabled
        self.control = InspectionControl(browser) if control else None
        self.open_window = open_window
        self.frames_changed = threading.Condition()
        self.closed = False
        self.frame = None
        self.last_request = 0.0
        self.capture_count = 0
        self.capture_ms = 0.0
        self.server = self.thread = self.task = self.window = None
        self.loop = None
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.control_prefix = ("/control-" + secrets.token_urlsafe(24) + "/") if control else None
        self.url = None
        self.control_url = None
        self.events = deque(maxlen=100)
        self.event_lock = threading.Lock()
        self.event_id = 0
        self.offer = None

    def mark_offer(self, offer):
        # Only the local viewer receives this marker. No binding into the game page.
        with self.event_lock:
            self.offer = offer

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
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def _send(self, status, data, content_type, extra_headers=None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                length = self.headers.get("Content-Length", "")
                body = b""
                if length.isdecimal() and 0 < int(length) <= 65536:
                    self.connection.settimeout(2)
                    body = self.rfile.read(int(length))
                if (
                    owner.control
                    and owner.control_prefix
                    and owner.loop is not None
                    and self.path == owner.control_prefix + "api"
                ):
                    try:
                        event = json.loads(body.decode("utf-8"))
                        fut = asyncio.run_coroutine_threadsafe(owner.control.dispatch(event), owner.loop)
                        # Reading the parked map at recording boundaries may take several seconds.
                        result = fut.result(timeout=60 if event["type"] in {"record_begin", "record_save", "status", "return"} else 15)
                        payload = json.dumps({"ok": True, "result": result}, ensure_ascii=False).encode("utf-8")
                        self._send(200, payload, "application/json; charset=utf-8")
                    except Exception as exc:
                        payload = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
                        self._send(400, payload, "application/json; charset=utf-8")
                    return
                self.send_error(501)

            def do_GET(self):
                is_control = bool(owner.control and owner.control_prefix and self.path.startswith(owner.control_prefix))
                base = owner.control_prefix if is_control else owner.prefix
                if not self.path.startswith(base):
                    self.send_error(404)
                    return
                rel = self.path[len(base):]
                rel_path, _, query = rel.partition("?")
                if rel_path == "":
                    if is_control:
                        bridge = (
                            "<script>"
                            "window.inspectionControl=async(ev)=>{"
                            "const r=await fetch('api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(ev)});"
                            "const d=await r.json();"
                            "if(!r.ok||!d.ok)throw new Error(d.error||'控制请求失败');"
                            "return d.result;"
                            "};"
                            "</script>"
                            '<script src="control.js"></script>'
                        )
                        html = PAGE.replace("</html>", bridge + "</html>")
                        data, content_type = html.encode("utf-8"), "text/html; charset=utf-8"
                    else:
                        data, content_type = PAGE.encode("utf-8"), "text/html; charset=utf-8"
                elif is_control and rel_path == "control.js":
                    data = Path(__file__).with_name("control.js").read_bytes()
                    content_type = "application/javascript; charset=utf-8"
                elif rel_path == "offer.json":
                    with owner.event_lock:
                        data = json.dumps(owner.offer, ensure_ascii=False).encode("utf-8")
                    content_type = "application/json; charset=utf-8"
                elif rel_path == "events.json":
                    with owner.event_lock:
                        data = json.dumps(list(owner.events), ensure_ascii=False).encode("utf-8")
                    content_type = "application/json; charset=utf-8"
                elif rel_path == "frame.jpg":
                    if query and not (query.startswith("after=") and query[6:].isascii()
                                      and query[6:].isdigit() and len(query) < 25):
                        self.send_error(400)
                        return
                    owner.last_request = time.monotonic()
                    with owner.frames_changed:
                        if query:
                            after = int(query[6:])
                            owner.frames_changed.wait_for(
                                lambda: owner.closed or (owner.frame and owner.capture_count != after),
                                timeout=1,
                            )
                            if owner.closed or not owner.frame or owner.capture_count == after:
                                self.send_response(204)
                                self.send_header("Cache-Control", "no-store")
                                self.end_headers()
                                return
                        frame, sequence = owner.frame, owner.capture_count
                    if frame is None:
                        self.send_error(503, "Waiting for game video")
                        return
                    data, captured_at = frame
                    content_type = "image/jpeg"
                    self._send(
                        200,
                        data,
                        content_type,
                        {"X-Frame-Id": str(sequence), "X-Frame-Age": str(time.monotonic() - captured_at)},
                    )
                    return
                else:
                    self.send_error(404)
                    return
                self._send(200, data, content_type)

            def log_message(self, *_):
                pass

        # Compose publishes this optional read-only listener on host loopback.
        variable = "CLOUD_NTE_CONTROL_PORT" if self.control else "CLOUD_NTE_VIEWER_PORT"
        port = int(os.environ.get(variable, "0"))
        self.server = ThreadingHTTPServer(("0.0.0.0" if port else "127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}{self.prefix}"
        if self.control and self.control_prefix:
            self.control_url = f"http://127.0.0.1:{self.server.server_port}{self.control_prefix}"

    async def __aenter__(self):
        if not self.enabled:
            return self
        try:
            self.loop = asyncio.get_running_loop()
            self.start_server()
            # External viewers never receive the private Playwright binding.
            if self.open_window:
                self.window = BrowserSession(self.browser.chrome, self.output / "viewer-profile",
                                             headless=False, viewport={"width": 1280, "height": 720})
                await self.window.__aenter__()
            if self.control and self.window:
                page = self.window.page
                async def handle(source, event):
                    if source["frame"] != page.main_frame or page.url != self.url:
                        return None
                    return await self.control.dispatch(event)
                await page.expose_binding("inspectionControl", handle)
                await page.add_init_script(path=Path(__file__).with_name("control.js"))
            if self.window:
                await self.window.page.goto(self.url, wait_until="domcontentloaded")
            self.task = asyncio.create_task(self.capture(), name="inspection-view-only")
            meta = {"url": self.url, "read_only": True, "control_window": bool(self.control and self.window)}
            if self.control_url:
                meta["control_url"] = self.control_url
            (self.output / "viewer.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            out = {"viewer": self.url, "read_only": True, "control_window": meta["control_window"]}
            if self.control_url:
                out["control_url"] = self.control_url
            print(json.dumps(out), flush=True)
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
                        frame = (base64.b64decode(data), time.monotonic())
                        with self.frames_changed:
                            self.frame = frame
                            self.capture_count += 1
                            self.frames_changed.notify_all()
                        self.capture_ms += (time.monotonic()-started)*1000
                except Exception:
                    # A preview failure never takes over or interrupts game input.
                    pass
            # Only the latest frame is kept; slow viewers never build a queue.
            await asyncio.sleep(max(.002, (1/24 if started-self.last_request < 5 else .125)-(time.monotonic()-started)))

    async def __aexit__(self, *_):
        with self.frames_changed:
            self.closed = True
            self.frames_changed.notify_all()
        if self.control:
            await self.control.stop()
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
