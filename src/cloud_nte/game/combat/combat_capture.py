"""Copy only HUD tiles from the decoded video; latest frame wins, without an OCR queue."""

import asyncio
import base64
import time
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.runtime.browser import TaskError

# Coordinates in the game's 1920 x 1080 reference frame, packed into a small atlas.
TILES = {
    **{
        f"slot{i + 1}": (1740, y - 55, 111, 111, i * 111, 0)
        for i, y in enumerate((247, 380, 513, 646))
    },
    "e": (1640, 935, 71, 66, 444, 0),
    "q": (1778, 935, 71, 66, 515, 0),
    "health": (805, 1003, 315, 27, 444, 70),
    "counter": (38, 259, 270, 119, 0, 111),
    "boss": (525, 70, 870, 18, 0, 230),
    "cycle": (708, 987, 50, 50, 760, 0),
    **{
        f"reaction{i + 1}": (1811, y - 36, 48, 48, 270 + i * 48, 111)
        for i, y in enumerate((247, 380, 513, 646))
    },
    **{
        f"switch{i + 1}": (1860, y - 10, 30, 30, 470 + i * 30, 111)
        for i, y in enumerate((247, 380, 513, 646))
    },
}
ATLAS_SIZE = (870, 248)

CAPTURE = """async ({tiles,width,height,jpeg,captureKey}) => {
 const video=document.querySelector('#gameVideo video');
 if (!video || video.readyState<2 || !video.videoWidth) return {error:'no_video'};
 let state=window[captureKey];
 if (!state || state.video!==video) {
   if(state?.callback) state.video.cancelVideoFrameCallback?.(state.callback);
   const canvas=document.createElement('canvas'); canvas.width=width;canvas.height=height;
   state=window[captureKey]={video,canvas,ctx:canvas.getContext('2d',{willReadFrequently:true}),
      frame:0,at:performance.now(),mediaTime:video.currentTime,lastRead:-1,callback:0};
   if(video.requestVideoFrameCallback){
     const next=(now,meta)=>{state.frame=meta.presentedFrames;state.at=now;state.mediaTime=meta.mediaTime;
       if(window[captureKey]===state)state.callback=video.requestVideoFrameCallback(next);};
     state.callback=video.requestVideoFrameCallback(next);
   }
 }
 if(state.canvas.width!==width || state.canvas.height!==height){
   state.canvas.width=width;state.canvas.height=height;
 }
 if(!video.requestVideoFrameCallback){
   const n=video.getVideoPlaybackQuality().totalVideoFrames;
   if(n!==state.frame){state.frame=n;state.at=performance.now();state.mediaTime=video.currentTime;}
 }
 if(state.frame===state.lastRead) return {unchanged:true,ageMs:performance.now()-state.at};
 const start=performance.now();
 // The callback may advance during an asynchronous software frame copy.
 const {frame,mediaTime,at}=state;
 try{
   const source=window.__cloudNteVideoSource ? await window.__cloudNteVideoSource(video,state) : video;
   for(const [x,y,w,h,dx,dy,dw=w,dh=h] of Object.values(tiles))
     state.ctx.drawImage(source,x*video.videoWidth/1920,y*video.videoHeight/1080,
       w*video.videoWidth/1920,h*video.videoHeight/1080,dx,dy,dw,dh);
   const data=state.canvas.toDataURL(jpeg?'image/jpeg':'image/png',.90).split(',')[1];
   state.lastRead=frame;
   return {data,frame,mediaTime,ageMs:start-at,
      canvasMs:performance.now()-start,rvfc:!!video.requestVideoFrameCallback};
 }catch(error){return {error:'canvas_unavailable',reason:error.name};}
} """


@dataclass(frozen=True)
class VideoTiles:
    pixels: object
    captured_at: float
    frame_id: float
    media_time: float
    latency_ms: float
    source: str
    rvfc: bool = False
    layout: dict | None = None

    def tile(self, name):
        _, _, w, h, x, y, *destination = (self.layout or TILES)[name]
        if destination:
            w, h = destination
        return self.pixels[y : y + h, x : x + w]


class VideoTileSource:
    def __init__(self, game, *, capture_key="__cloudNteCombatCapture"):
        self.game = game
        self.capture_key = capture_key
        self.jpeg = False
        self.fallback = False
        self.layout = dict(TILES)
        self.size = ATLAS_SIZE
        self.last_data = None
        self.last_captured_at = None

    def set_extra_regions(self, regions, *, include_combat=True):
        layout, width, height = (dict(TILES), *ATLAS_SIZE) if include_combat else ({}, 0, 0)
        for name, region in regions.items():
            x, y, w, h, *destination = region
            if name in layout or min(x, y) < 0 or min(w, h) <= 0 or x + w > 1920 or y + h > 1080:
                raise ValueError("Invalid mechanic capture region")
            if destination and (len(destination) != 2 or min(destination) <= 0):
                raise ValueError("Invalid capture size")
            dw, dh = destination or (w, h)
            layout[name] = (x, y, w, h, 0, height, *destination)
            width, height = max(width, dw), height + dh
        self.layout, self.size = layout, (width, height)

    async def capture(self):
        start = time.monotonic()
        layout, size = self.layout, self.size
        if not self.fallback:
            result = await self.game.browser.page.evaluate(
                CAPTURE,
                {
                    "tiles": layout,
                    "width": size[0],
                    "height": size[1],
                    "jpeg": self.jpeg,
                    "captureKey": self.capture_key,
                },
            )
            if result.get("error") == "canvas_unavailable":
                self.fallback = True
                self.game.ctx.log("视频局部读取不可用，回退截图；实际采样频率会降低")
            elif result.get("error"):
                await self.game.site.raise_service_error()
                raise TaskError("no_video", "战斗画面流不可用，停止输入")
            elif result.get("unchanged"):
                return None
            else:
                self.last_data = base64.b64decode(result["data"])
                pixels = cv2.imdecode(np.frombuffer(self.last_data, np.uint8), cv2.IMREAD_COLOR)
                if pixels is None or pixels.shape[:2] != (size[1], size[0]):
                    raise TaskError("combat_frame_invalid", "战斗区域数据异常，停止输入")
                self.last_captured_at = start - result["ageMs"] / 1000
                return VideoTiles(
                    pixels,
                    self.last_captured_at,
                    result["frame"],
                    result["mediaTime"],
                    (time.monotonic() - start) * 1000,
                    "video_tiles",
                    result["rvfc"],
                    layout,
                )
        frame = await self.game.frame(fresh=True)
        self.last_data = frame.data
        self.last_captured_at = start
        full = cv2.resize(frame.pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
        pixels = np.zeros((size[1], size[0], 3), np.uint8)
        for x, y, w, h, dx, dy, *destination in layout.values():
            tile = full[y : y + h, x : x + w]
            if destination:
                w, h = destination
                tile = cv2.resize(tile, (w, h), interpolation=cv2.INTER_AREA)
            pixels[dy : dy + h, dx : dx + w] = tile
        return VideoTiles(
            pixels,
            start,
            frame.captured_at,
            frame.captured_at,
            (time.monotonic() - start) * 1000,
            "screenshot",
            layout=layout,
        )

    async def close(self):
        try:
            await self.game.browser.page.evaluate("""key => {
              const state=window[key];delete window[key];
              if(state?.callback)state.video.cancelVideoFrameCallback?.(state.callback);
            }""", self.capture_key)
        except Exception:
            pass


async def benchmark(game, *, seconds=10):
    from cloud_nte.game.combat.combat_hud import observe_fast
    from cloud_nte.game.combat.continuous_combat import percentiles, process_usage

    source = VideoTileSource(game)
    samples, valid, latencies = [], 0, []
    start = time.monotonic()
    cpu_start, rss_peak = process_usage()
    hud = None
    try:
        while time.monotonic() - start < seconds:
            tick = time.monotonic()
            tiles = await source.capture()
            if tiles:
                hud = observe_fast(tiles)
                valid += int(hud.active_slot is not None and hud.health_ratio is not None)
                samples.append(tiles.captured_at)
                latencies.append(tiles.latency_ms)
            _, rss = process_usage()
            rss_peak = max(rss_peak, rss)
            await asyncio.sleep(max(0.005, 0.1 - (time.monotonic() - tick)))
        cpu, _ = process_usage()
        elapsed = time.monotonic() - start
        result = {
            "seconds": round(elapsed, 2),
            "frames": len(samples),
            "hud_valid_frames": valid,
            "hud_hz": round((len(samples) - 1) / (samples[-1] - samples[0]), 2)
            if len(samples) > 1
            else 0,
            "capture_ms": percentiles(latencies),
            "cpu_percent": round((cpu - cpu_start) / elapsed * 100, 1),
            "rss_peak_mb": round(rss_peak / 1024**2, 1),
            "source": "screenshot" if source.fallback else "video_tiles",
            "ocr_calls": 0,
        }
        if tiles and game.ctx.artifact_dir:
            ok, png = cv2.imencode(".png", tiles.pixels)
            if ok:
                (game.ctx.artifact_dir / "combat_tiles_probe.png").write_bytes(png.tobytes())
        return result
    finally:
        await source.close()
