"""Observe decoded remote game audio without changing playback or requesting capture."""
from __future__ import annotations

import asyncio
import time
import wave
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

RTC_INIT = """(() => {
  if (!window.RTCPeerConnection || window.__nteRemoteAudio) return;
  const tracks = window.__nteRemoteAudio = new Set();
  window.RTCPeerConnection = new Proxy(window.RTCPeerConnection, {
    construct(target,args,newTarget) {
      const pc=Reflect.construct(target,args,newTarget);
      pc.addEventListener('track', ({track}) => {
        if(track.kind !== 'audio') return;
        tracks.add(track);
        track.addEventListener('ended',()=>tracks.delete(track),{once:true});
        pc.addEventListener('connectionstatechange',()=>{
          if(pc.connectionState === 'closed') tracks.delete(track);
        });
      });
      return pc;
    }
  });
})()"""

READ = """async () => {
 const media = [...document.querySelectorAll('audio,video')];
 const tracks = [...(window.__nteRemoteAudio || []),
   ...media.flatMap(el => el.srcObject?.getAudioTracks?.() || [])];
 const track = tracks.find(t => t.readyState === 'live' && !t.muted);
 let s = window.__nteAudioReader;
 if (s && s.track !== track) {await s.ctx.close(); delete window.__nteAudioReader; s=null;}
 if (!track) return {status:'no_live_audio',tracks:tracks.length,
   media:media.map(el=>({tag:el.tagName,ready:el.readyState,
     stream:!!el.srcObject,decodedAudioBytes:el.webkitAudioDecodedByteCount || 0}))};
 if (!s) {
   const ctx = new AudioContext({sampleRate:16000});
   const node = ctx.createAnalyser(); node.fftSize=8192;
   const src=ctx.createMediaStreamSource(new MediaStream([track]));
   const sink=ctx.createGain();sink.gain.value=0;
   src.connect(node);node.connect(sink);sink.connect(ctx.destination);
   s=window.__nteAudioReader={ctx,node,src,track};
 }
 if (s.ctx.state !== 'running') return {status:s.ctx.state,tracks:tracks.length};
 const buf=new Float32Array(s.node.fftSize);
 s.node.getFloatTimeDomainData(buf);
 return {status:'reading',clock:s.ctx.currentTime,rate:s.ctx.sampleRate,
         id:track.id,pcm:Array.from(buf)};
}"""


@lru_cache(maxsize=1)
def dodge_sample():
    with wave.open(str(Path(__file__).parents[1] / "assets" / "dodge.wav")) as wav:
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        mono = pcm.reshape(-1, wav.getnchannels()).mean(axis=1).astype(np.float32)
        return cv2.resize(mono[:, None], (1, round(len(mono)*16000/wav.getframerate())),
                          interpolation=cv2.INTER_AREA)


def score(pcm):
    signal = np.asarray(pcm, np.float32).reshape(-1, 1)
    template = dodge_sample()
    if len(signal) < len(template) or np.max(np.abs(signal)) < .001:
        return 0.
    return float(cv2.matchTemplate(signal, template, cv2.TM_CCOEFF_NORMED).max())


async def close_reader(page):
    await page.evaluate("async () => {const s=window.__nteAudioReader; if(s){delete window.__nteAudioReader; await s.ctx.close()}}")


async def audio_probe(game, command):
    page = game.browser.page
    frame = page.main_frame
    documents = []
    for candidate in page.frames:
        row = await candidate.evaluate(READ)
        documents.append({k: v for k, v in row.items() if k in {"status", "tracks", "media"}})
        if row["status"] == "reading":
            frame = candidate
            break
        await close_reader(candidate)
    readings = []
    try:
        for _ in range(12):
            row = await frame.evaluate(READ)
            pcm = row.pop("pcm", [])
            if pcm:
                row.update(peak=float(np.max(np.abs(pcm))), score=score(pcm))
            readings.append(row)
            await asyncio.sleep(.12)
    finally:
        await close_reader(frame)
    return {"samples": readings, "documents": documents,
            "clock_advanced": len({r.get("clock") for r in readings if "clock" in r})>1,
            "non_silent": any(r.get("peak",0)>.001 for r in readings)}


class AudioDodge:
    def __init__(self):
        self.interrupt = asyncio.Event()
        self.until = 0.
        self.windows = self.non_silent = self.hits = 0
        self.clock = None
        self.status = None
        self.source = None

    async def listen(self, game):
        last_hit = 0.
        page = game.browser.page
        self.source = page
        next_scan = 0.
        while True:
            if self.source != page and self.source.is_detached():
                self.source = page
            row = await self.source.evaluate(READ)
            if row["status"] == "no_live_audio" and getattr(page, "frames", ()) and time.monotonic() >= next_scan:
                next_scan = time.monotonic() + 3
                for frame in page.frames:
                    if frame == getattr(self.source, "main_frame", self.source):
                        continue
                    candidate = await frame.evaluate(READ)
                    if candidate["status"] == "reading":
                        self.source, row = frame, candidate
                        break
                    await close_reader(frame)
            clock = (row.get("id"), row.get("clock"))
            pcm = row.get("pcm", [])
            status = row["status"]
            if pcm and clock != self.clock:
                status = "active" if np.max(np.abs(pcm)) > .001 else "silent"
                self.windows += 1
                self.non_silent += int(status == "active")
                now = time.monotonic()
                if score(pcm) >= .45 and now-last_hit >= .65:
                    self.hits += 1
                    self.until = now+.20
                    self.interrupt.set()
                    last_hit = now
                    game.ctx.log("检测到闪避提示音")
            elif pcm:
                status = "stalled"
            if status != self.status:
                game.ctx.log("闪避音轨状态 " + status)
                self.status = status
            self.clock = clock
            await asyncio.sleep(.10)
