"""Explicit developer recording only; private frames never enter the normal task path."""

import asyncio
import base64
import json
import re
import threading
import time
from concurrent.futures import Future
from contextlib import asynccontextmanager, nullcontext
from urllib.request import Request, urlopen

from cloud_nte.runtime.browser import game_session_failure
from cloud_nte.runtime.vision import video_writer


def record_heist_gallery(game, trace):
    return record_game_round(game, f"heist-gallery-{time.time_ns()}", "gallery", required=False)


def _write_preview_video(viewer, path, origin, stop, ready):
    """Encode the viewer's existing JPEGs outside Chromium, on the action clock."""
    import cv2
    import numpy as np

    writer = previous = None
    sequence = viewer.capture_count
    count = 0
    last_frame = origin
    try:
        while not stop.is_set():
            with viewer.frames_changed:
                viewer.last_request = time.monotonic()
                viewer.frames_changed.wait_for(
                    lambda: viewer.closed or stop.is_set() or viewer.capture_count != sequence, timeout=.25)
                if stop.is_set():
                    break
                if viewer.closed or time.monotonic() - last_frame > 8.:
                    raise RuntimeError("录像未收到新的诊断台画面")
                if sequence == viewer.capture_count:
                    continue
                sequence = viewer.capture_count
                data, last_frame = viewer.frame
            due = int((last_frame - origin) * 12) + 1
            if due <= count:
                continue
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                raise RuntimeError("无法解码诊断台录像帧")
            if writer is None:
                h, w = frame.shape[:2]
                writer = video_writer(path, "VP80", 12., (w, h))
                if not writer.isOpened():
                    raise RuntimeError("无法打开诊断录像 WebM 编码器")
            while count < due - 1:
                writer.write(previous if previous is not None else frame)
                count += 1
            writer.write(frame)
            previous = frame
            count += 1
            if not ready.done():
                ready.set_result(None)
    except BaseException as error:
        if not ready.done():
            ready.set_exception(error)
        raise
    finally:
        if writer is not None:
            writer.release()


@asynccontextmanager
async def record_game_round(
    game, name, video_name, *, required=True, start_on_input=False, viewer=None, output_root=None
):
    """Capture the game video track and timestamp presented frames and DOM input on one clock."""
    folder = (output_root or game.ctx.artifact_dir) / name
    folder.mkdir(parents=True)
    done = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()
    last_event_at = None
    ended = False

    async def capture():
        nonlocal last_event_at
        page = game.browser.page
        path = folder / f"{video_name}.webm"
        use_preview = viewer is not None and not start_on_input
        with (nullcontext(None) if use_preview else path.open("wb")) as video, (folder / "timeline.jsonl").open("w", encoding="utf-8") as timeline:
            before = time.perf_counter()
            anchor = await page.evaluate("""([startOnInput, preview]) => {
              const v=document.querySelector('#gameVideo video');
              const source=v.srcObject?.getVideoTracks?.().find(t=>t.readyState==='live');
              const tracks=preview ? [] : (source ? [source.clone()] : v.captureStream().getTracks());
              let r;
              if(!preview)try {
                const track=tracks.find(t=>t.kind==='video');
                r=new MediaRecorder(new MediaStream([track]), {mimeType:'video/webm;codecs=vp8', videoBitsPerSecond:6000000});
              } catch(error) {for(const t of tracks)t.stop();throw error}
              const s=window.__heistGallery={r,tracks,chunks:[],events:[],v,recording:false};
              if(r)r.ondataavailable=e=>{if(e.data.size)s.chunks.push(e.data)};
              const frame=(at,m)=>{
                if(s.recording)s.events.push({type:'frame',at,display:m.expectedDisplayTime,media:m.mediaTime,frame:m.presentedFrames});
                s.frame=v.requestVideoFrameCallback(frame);
              };
              s.frame=v.requestVideoFrameCallback(frame);
              s.begin=()=>{if(!s.recording){r?.start(1000);s.recording=true;s.events.push({type:'recording_start',at:performance.now()})}};
              s.key=e=>{if(e.type==='keydown'){s.begin();if(['KeyW','KeyS'].includes(e.code))s.drove=true}if(s.recording)s.events.push({type:e.type,at:performance.now(),key:e.code})};
              for(const t of ['keydown','keyup']) window.addEventListener(t,s.key,true);
              s.mouse=e=>{if(e.type==='mousedown')s.begin();if(!s.recording)return;const rect=v.getBoundingClientRect();s.events.push({type:e.type,at:performance.now(),
                x:(e.clientX-rect.left)/rect.width,y:(e.clientY-rect.top)/rect.height,target:e.target.id,
                button:e.button,buttons:e.buttons,dx:e.movementX,dy:e.movementY,wheelX:e.deltaX,wheelY:e.deltaY,
                locked:!!document.pointerLockElement,relative:e.type==='mousemove'&&(!e.isTrusted||!!document.pointerLockElement)})};
              for(const t of ['mousedown','mouseup','mousemove','wheel']) window.addEventListener(t,s.mouse,true);
              const at=performance.now();if(!startOnInput)s.begin();return at;
            }""", [start_on_input, use_preview])
            after = time.perf_counter()
            last_event_at = anchor
            timeline.write(json.dumps({"type":"clock", "at":anchor, "local_before":before, "local_after":after,
                                       "utc_epoch":time.time(), "video_clock":"viewer_cfr_12" if use_preview else "media_recorder"}) + "\n")
            timeline.flush()
            async def drain():
                nonlocal last_event_at, ended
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
                    last_event_at = event["at"]
                    ended |= event["type"] == "recording_end"
                if video is not None:
                    video.flush()
                timeline.flush()
            stop_encoder = threading.Event()
            encoder = None
            try:
                if use_preview:
                    first_frame = Future()
                    encoder = asyncio.create_task(asyncio.to_thread(
                        _write_preview_video, viewer, path, (before+after)/2, stop_encoder, first_frame))
                    await asyncio.wrap_future(first_frame)
                ready.set_result(None)
                game.ctx.log(f"{'录像已就绪，首次操作开始采集' if start_on_input else '已开始录制游戏画面及按键'} · {name}")
                while not done.is_set():
                    if encoder is not None and encoder.done():
                        await encoder
                    await drain()
                    await asyncio.sleep(.5)
            finally:
                try:
                    if failure := game_session_failure(game.browser):
                        raise failure
                    await page.evaluate("""async clean => {
                      const {r,v,frame,key,mouse,tracks}=window.__heistGallery;
                      if(clean&&window.__heistGallery.recording)window.__heistGallery.events.push({type:'recording_end',at:performance.now()});
                      window.__heistGallery.recording=false;
                      v.cancelVideoFrameCallback(frame);
                      for(const t of ['keydown','keyup']) window.removeEventListener(t,key,true);
                      for(const t of ['mousedown','mouseup','mousemove','wheel']) window.removeEventListener(t,mouse,true);
                      try {if(r&&r.state!=='inactive')await new Promise(resolve=>{r.onstop=resolve;r.stop()})}
                      finally {for(const track of tracks)track.stop()}
                    }""", encoder is None or not encoder.done())
                    await drain()
                    await page.evaluate("delete window.__heistGallery")
                finally:
                    if encoder is not None:
                        stop_encoder.set()
                        await encoder

    async def observe():
        try:
            await capture()
        except Exception as error:
            reason = game_session_failure(game.browser, error) or error
            if last_event_at is not None and not ended:
                with (folder / "timeline.jsonl").open("a", encoding="utf-8") as timeline:
                    timeline.write(json.dumps({"type":"recording_interrupted", "at":last_event_at,
                                               "observed_utc_epoch":time.time(),
                                               "reason":getattr(reason, "code", "recording_error")}) + "\n")
            game.ctx.log(f"游戏录像中断 · {name} · {reason}")
            if not ready.done():
                if required:
                    ready.set_exception(reason)
                else:
                    ready.set_result(None)
            elif required:
                if reason is error:
                    raise
                raise reason from error
    worker = asyncio.create_task(observe())
    try:
        await ready
        yield folder
    except BaseException:
        # The action owns its failure receipt. A dying recorder must not replace
        # that error (or a manual cancellation) during context-manager cleanup.
        done.set()
        await asyncio.gather(worker, return_exceptions=True)
        raise
    else:
        done.set()
        await worker


async def start_manual_reference(game, *, camp_start=None):
    """Keep capture independent of the automation task that takeover cancels."""
    directory = game.ctx.artifact_dir
    url = json.loads((directory / "viewer.json").read_text(encoding="utf-8"))["control_url"] + "api"
    prefix = "manual-camp-reference" if camp_start is not None else "manual-police-reference"
    name = f"{prefix}-{time.time_ns()}"
    ready = asyncio.get_running_loop().create_future()

    def status():
        request = Request(url, data=b'{"type":"status"}', headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=4) as response:
            return json.load(response)["result"]["active"]

    async def follow_takeover():
        try:
            async with record_game_round(game, name, "drive", start_on_input=camp_start is not None):
                if camp_start is not None:
                    (directory / name / "start.json").write_text(json.dumps(camp_start, ensure_ascii=False, indent=2), encoding="utf-8")
                ready.set_result(name)
                started = False
                released_at = None
                while True:
                    try:
                        active = await asyncio.to_thread(status)
                    except OSError:
                        await asyncio.sleep(.5)
                        continue
                    if started and not active:
                        if camp_start is None:
                            break
                        drove = await game.browser.page.evaluate("() => !!window.__heistGallery?.drove")
                        if drove:
                            released_at = released_at or time.monotonic()
                            if time.monotonic() - released_at >= 4.:
                                break
                    else:
                        released_at = None
                    started |= active
                    await asyncio.sleep(.2)
            if camp_start is not None:
                (directory / name / "finished.json").write_text(json.dumps({"returned_at": time.time()}), encoding="utf-8")
            game.ctx.log(f"已保存手动示范画面与输入 · {name}")
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
            game.ctx.log(f"手动示范录像未正常结束 · {error}")

    game.manual_reference_task = asyncio.create_task(follow_takeover(), name="manual-police-reference")
    return await ready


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
