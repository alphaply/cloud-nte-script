"""Explicit developer recording only; private frames never enter the normal task path."""

import asyncio
import base64
import json
import re
import time
from contextlib import asynccontextmanager


@asynccontextmanager
async def record_heist_gallery(game, trace):
    """Capture the game video track and timestamp presented frames and DOM input on one clock."""
    folder = game.ctx.artifact_dir / f"heist-gallery-{time.time_ns()}"
    folder.mkdir()
    done = asyncio.Event()

    async def capture():
        page = game.browser.page
        with (folder / "gallery.webm").open("wb") as video, (folder / "timeline.jsonl").open("w", encoding="utf-8") as timeline:
            before = time.perf_counter()
            anchor = await page.evaluate("""() => {
              const v=document.querySelector('#gameVideo video');
              const track=v.captureStream().getVideoTracks()[0];
              const r=new MediaRecorder(new MediaStream([track]), {mimeType:'video/webm;codecs=vp8', videoBitsPerSecond:6000000});
              const s=window.__heistGallery={r,chunks:[],events:[],v};
              r.ondataavailable=e=>{if(e.data.size)s.chunks.push(e.data)};
              const frame=(at,m)=>{
                s.events.push({type:'frame',at,display:m.expectedDisplayTime,media:m.mediaTime,frame:m.presentedFrames});
                s.frame=v.requestVideoFrameCallback(frame);
              };
              s.frame=v.requestVideoFrameCallback(frame);
              s.key=e=>s.events.push({type:e.type,at:performance.now(),key:e.code});
              for(const t of ['keydown','keyup']) window.addEventListener(t,s.key,true);
              s.mouse=e=>{const rect=v.getBoundingClientRect();s.events.push({type:e.type,at:performance.now(),
                x:(e.clientX-rect.left)/rect.width,y:(e.clientY-rect.top)/rect.height,target:e.target.id,
                locked:!!document.pointerLockElement})};
              for(const t of ['mousedown','mouseup']) window.addEventListener(t,s.mouse,true);
              const at=performance.now();r.start(1000);return at;
            }""")
            after = time.perf_counter()
            timeline.write(json.dumps({"type":"clock", "at":anchor, "local_before":before, "local_after":after}) + "\n")
            game.ctx.log(f"粉爪 · 逐帧录像已开始（含大厅电梯） · {folder.name}")
            async def drain():
                batch = await page.evaluate("""async () => {
                  const s=window.__heistGallery, events=s.events.splice(0), chunks=s.chunks.splice(0);
                  const data=await Promise.all(chunks.map(blob=>new Promise((resolve,reject)=>{
                    const f=new FileReader();f.onload=()=>resolve(f.result.split(',')[1]);f.onerror=reject;f.readAsDataURL(blob);
                  })));
                  return {events,data};
                }""")
                for chunk in batch["data"]:
                    video.write(base64.b64decode(chunk))
                for event in batch["events"]:
                    timeline.write(json.dumps(event) + "\n")
                video.flush()
                timeline.flush()
            try:
                while not done.is_set():
                    await drain()
                    await asyncio.sleep(.5)
            finally:
                await page.evaluate("""async () => {
                  const {r,v,frame,key,mouse}=window.__heistGallery;
                  v.cancelVideoFrameCallback(frame);
                  for(const t of ['keydown','keyup']) window.removeEventListener(t,key,true);
                  for(const t of ['mousedown','mouseup']) window.removeEventListener(t,mouse,true);
                  if(r.state!=='inactive')await new Promise(resolve=>{r.onstop=resolve;r.stop()});
                }""")
                await drain()
                await page.evaluate("delete window.__heistGallery")

    async def observe():
        try:
            await capture()
        except Exception as error:
            game.ctx.log(f"粉爪 · 藏品层录像异常 · {error}")
    worker = asyncio.create_task(observe())
    try:
        yield
    finally:
        done.set()
        await worker


async def record_video(browser, output, label, seconds):
    if not re.fullmatch(r"[a-z0-9_]{1,60}", label):
        raise ValueError("Invalid recording label")
    folder = output / label
    folder.mkdir(exist_ok=True)
    start = time.monotonic()
    frames = []
    while time.monotonic() - start < seconds:
        tick = time.monotonic()
        data = await browser.page.evaluate("""() => {
          const v=document.querySelector('#gameVideo video');if(!v||v.readyState<2)return null;
          const c=document.createElement('canvas');c.width=1920;c.height=1080;
          c.getContext('2d').drawImage(v,0,0,1920,1080);
          return {data:c.toDataURL('image/jpeg',0.92).split(',')[1],mediaTime:v.currentTime};
        }""")
        if data:
            filename = f"{len(frames):04}.jpg"
            (folder / filename).write_bytes(base64.b64decode(data["data"]))
            frames.append({"file": filename, "at": tick - start, "media_time": data["mediaTime"]})
        await asyncio.sleep(max(0.01, 0.125 - (time.monotonic() - tick)))
    (folder / "frames.json").write_text(json.dumps(frames), encoding="utf-8")
    print(json.dumps({"recording": label, "frames": len(frames)}), flush=True)
