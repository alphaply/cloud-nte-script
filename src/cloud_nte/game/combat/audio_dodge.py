"""Observe decoded remote game audio without changing playback or requesting capture."""
from __future__ import annotations

import asyncio
import base64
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

# Some cloud SDKs decode PCM directly into Web Audio. Remember speaker-bound
# connections from document start, and branch them only while a probe is reading.
OUTPUT_INIT = """(() => {
 if (!window.AudioNode || window.__nteOutput) return;
 const proto = AudioNode.prototype, connect = proto.connect, disconnect = proto.disconnect;
 const edges = new Set(), ignore = new WeakSet();
 let tap;
 function detach(edge) {
   if (!edge.attached) return;
   try { disconnect.call(edge.node.deref(), tap.analyser, edge.port); } catch {}
   edge.attached = false;
 }
 function attach(edge) {
   const node = edge.node.deref();
   if (!node || node.context.state === 'closed') { edges.delete(edge); return; }
   if (!tap || node.context !== tap.ctx || edge.attached) return;
   connect.call(node, tap.analyser, edge.port);
   edge.attached = true;
 }
 function stop() {
   for (const edge of edges) detach(edge);
   tap = null;
 }
 proto.connect = function(dest, port = 0) {
   const result = connect.apply(this, arguments);
   if (dest === this.context.destination && !ignore.has(this.context)) {
     for (const edge of edges) {
       const node = edge.node.deref();
       if (!node || node.context.state === 'closed') edges.delete(edge);
       if (node === this && edge.port === port) return result;
     }
     const edge = {node:new WeakRef(this), port, attached:false};
     edges.add(edge);
     attach(edge);
     if (this instanceof AudioScheduledSourceNode)
       this.addEventListener('ended', () => { detach(edge); edges.delete(edge); }, {once:true});
   }
   return result;
 };
 proto.disconnect = function(dest, port) {
   const result = disconnect.apply(this, arguments);
   for (const edge of edges) {
     if (edge.node.deref() === this && (dest === undefined || dest === edge.port ||
         (dest === this.context.destination && (port === undefined || port === edge.port)))) {
       detach(edge); edges.delete(edge);
     }
   }
   return result;
 };
 window.__nteOutput = {ignore, stop, read() {
   if (tap && (tap.ctx.state !== 'running' || ![...edges].some(e=>e.attached))) stop();
   if (!tap) {
     const node = [...edges].map(e=>e.node.deref()).find(n=>n?.context.state === 'running');
     if (!node) return null;
     const ctx = node.context, analyser = ctx.createAnalyser();
     analyser.fftSize = Math.min(32768, 2 ** Math.ceil(Math.log2(ctx.sampleRate * .48)));
     tap = {ctx, analyser, id:crypto.randomUUID()};
     for (const edge of edges) attach(edge);
   }
   const {ctx, analyser, id} = tap, buf = new Float32Array(analyser.fftSize);
   analyser.getFloatTimeDomainData(buf);
   const step = ctx.sampleRate / 16000;
   const pcm = new Float32Array(Math.min(3200, Math.floor(buf.length / step)));
   const offset = buf.length - Math.floor(pcm.length * step);
   for (let i=0; i<pcm.length; i++) {
     const begin = offset + Math.floor(i * step), end = Math.max(begin + 1, offset + Math.floor((i+1) * step));
     let sum = 0;
     for (let j=begin; j<end; j++) sum += buf[j];
     pcm[i] = sum / (end - begin);
   }
   return {status:'reading',source:'web_audio_output',clock:ctx.currentTime,
           rate:16000,id,pcm:Array.from(pcm)};
 }};
})()"""


READ = """async () => {
 const media = [...document.querySelectorAll('audio,video')];
 const tracks = [...(window.__nteRemoteAudio || []),
   ...media.flatMap(el => el.srcObject?.getAudioTracks?.() || [])];
 const live = t => t.readyState === 'live' && t.enabled && !t.muted;
 let track = tracks.find(live);
 let source = 'media_stream';
 // MSE players commonly use a blob URL instead of exposing a MediaStream.
 // Only stop derived capture tracks. The player's own tracks belong to the SDK.
 const captures = window.__nteMediaCaptures ||= new Map();
 for (const [el, entry] of captures) {
   if (!media.includes(el) || el.currentSrc !== entry.url || el.ended || track) {
     entry.stream?.getTracks().forEach(t => t.stop());
     captures.delete(el);
   }
 }
 if (!track) {
   for (const el of media) {
     if (el.srcObject || !el.currentSrc || el.paused || el.ended || el.readyState < 2 || !el.captureStream) continue;
     if (!captures.has(el)) {
       let stream;
       try { stream = el.captureStream(); } catch {}
       captures.set(el, {url:el.currentSrc, stream});
     }
     track = captures.get(el).stream?.getAudioTracks().find(live);
     if (track) { source = 'element_capture'; break; }
   }
 }
 let s = window.__nteAudioReader;
 if (s && s.track !== track) {await s.ctx.close(); delete window.__nteAudioReader; s=null;}
 if (!track) {
   const output = window.__nteOutput?.read();
   if (output) return output;
 } else window.__nteOutput?.stop();
 if (!track) return {status:'no_live_audio',tracks:tracks.length,
   media:media.map(el=>({tag:el.tagName,ready:el.readyState,
     stream:!!el.srcObject,muted:el.muted,volume:el.volume,
     streamTracks:(el.srcObject?.getTracks?.() || []).map(t=>({kind:t.kind,state:t.readyState,muted:t.muted})),
     decodedAudioBytes:el.webkitAudioDecodedByteCount || 0}))};
 if (!s) {
   const ctx = new AudioContext({sampleRate:16000});
   window.__nteOutput?.ignore.add(ctx);
   const node = ctx.createAnalyser(); node.fftSize=8192;
   const src=ctx.createMediaStreamSource(new MediaStream([track]));
   const sink=ctx.createGain();sink.gain.value=0;
   src.connect(node);node.connect(sink);sink.connect(ctx.destination);
   s=window.__nteAudioReader={ctx,node,src,track};
 }
 if (s.ctx.state !== 'running') return {status:s.ctx.state,tracks:tracks.length};
 const buf=new Float32Array(s.node.fftSize);
 s.node.getFloatTimeDomainData(buf);
 return {status:'reading',source,clock:s.ctx.currentTime,rate:s.ctx.sampleRate,
         id:track.id,pcm:Array.from(buf.subarray(-3200))};
}"""


@lru_cache(maxsize=2)
def dodge_sample(kind="dodge"):
    with wave.open(str(Path(__file__).parents[1] / "assets" / f"{kind}.wav")) as wav:
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        mono = pcm.reshape(-1, wav.getnchannels()).mean(axis=1).astype(np.float32)
        return cv2.resize(mono[:, None], (1, round(len(mono)*16000/wav.getframerate())),
                          interpolation=cv2.INTER_AREA)


# One binary payload per tick avoids serializing thousands of JS numbers
# through Playwright while screenshots and key events share the connection.
READ_CUE = """async () => {
  const row = await (""" + READ + """)();
  if (row.pcm) {
    const samples = Int16Array.from(row.pcm.slice(-3200), v => Math.round(Math.max(-1, Math.min(1,v))*32767));
    row.pcm16 = btoa(String.fromCharCode(...new Uint8Array(samples.buffer)));
    delete row.pcm;
  }
  return row;
}"""


def score(pcm, kind="dodge"):
    signal = np.asarray(pcm, np.float32).reshape(-1, 1)
    template = dodge_sample(kind)
    if len(signal) < len(template) or np.max(np.abs(signal)) < .001:
        return 0.
    return float(cv2.matchTemplate(signal, template, cv2.TM_CCOEFF_NORMED).max())


@lru_cache(maxsize=8)
def highpass_response(length):
    # Zero-phase magnitude of OK-NTE's forward/backward fourth-order 1 kHz
    # Butterworth at our decoded sample rate; no SciPy/librosa runtime needed.
    frequencies = np.fft.rfftfreq(length, 1 / 16000)
    warped = np.tan(np.pi * frequencies / 16000)
    ratio = np.tan(np.pi * 1000 / 16000) / np.maximum(warped, 1e-12)
    return 1 / (1 + ratio ** 8)


def normalized_highpass(samples):
    samples = np.asarray(samples, np.float32).ravel()
    filtered = np.fft.irfft(np.fft.rfft(samples) * highpass_response(len(samples)), n=len(samples))
    std = filtered.std()
    return (filtered / std if std else filtered).astype(np.float32)


@lru_cache(maxsize=2)
def cue_reference(kind):
    ref = normalized_highpass(dodge_sample(kind))
    # Pad by half a 200 ms observation at each end for "same" correlation.
    return np.pad(ref, (1600, 1599)).reshape(-1, 1)


def cue_scores(pcm):
    window = np.asarray(pcm, np.float32).ravel()[-3200:]
    if len(window) < 3200 or np.max(np.abs(window)) < .001:
        return {"dodge": 0., "counter": 0.}
    window = normalized_highpass(window).reshape(-1, 1)
    scores = {}
    for kind in ("dodge", "counter"):
        ref = cue_reference(kind)
        corr = cv2.matchTemplate(ref, window, cv2.TM_CCORR)
        scores[kind] = float(corr.max() / (len(ref) - 3199))
    return scores


def matched_cue_details(
    pcm,
    *,
    dodge_threshold: float = 0.13,
    counter_threshold: float = 0.12,
    dodge_weight: float = 1.25,
    counter_weight: float = 1.0,
) -> tuple[str | None, float, dict[str, float]]:
    scores = cue_scores(pcm)
    candidates = []
    if scores["dodge"] > dodge_threshold:
        candidates.append(("dodge", scores["dodge"], (scores["dodge"] / dodge_threshold) * dodge_weight))
    if scores["counter"] > counter_threshold:
        candidates.append(
            ("counter", scores["counter"], (scores["counter"] / counter_threshold) * counter_weight)
        )
    if not candidates:
        return None, 0.0, scores
    kind, raw_score, _ = max(candidates, key=lambda item: (item[2], item[1]))
    return kind, raw_score, scores


def matched_cue(
    pcm,
    *,
    dodge_threshold: float = 0.13,
    counter_threshold: float = 0.12,
    dodge_weight: float = 1.25,
    counter_weight: float = 1.0,
):
    return matched_cue_details(
        pcm,
        dodge_threshold=dodge_threshold,
        counter_threshold=counter_threshold,
        dodge_weight=dodge_weight,
        counter_weight=counter_weight,
    )[0]


async def close_reader(page):
    await page.evaluate("""async () => {
      window.__nteOutput?.stop();
      const s=window.__nteAudioReader;
      if(s){delete window.__nteAudioReader; await s.ctx.close()}
      for(const entry of window.__nteMediaCaptures?.values() || [])
        entry.stream?.getTracks().forEach(t=>t.stop());
      window.__nteMediaCaptures?.clear();
    }""")


async def audio_probe(game, command):
    page = game.browser.page
    session = await page.context.new_cdp_session(page)
    contexts = {}
    def record_context(event):
        context = event["context"]
        contexts[context["contextId"]] = context
    session.on("WebAudio.contextCreated", record_context)
    session.on("WebAudio.contextChanged", record_context)
    await session.send("WebAudio.enable")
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
                row.update(peak=float(np.max(np.abs(pcm))), cue_scores=cue_scores(pcm))
            readings.append(row)
            await asyncio.sleep(.12)
    finally:
        await close_reader(frame)
        await session.detach()
    return {"samples": readings, "documents": documents,
            "audio_contexts": [{k:v for k,v in ctx.items() if k != "contextId"} for ctx in contexts.values()],
            "clock_advanced": len({r.get("clock") for r in readings if "clock" in r})>1,
            "non_silent": any(r.get("peak",0)>.001 for r in readings)}


class AudioDodge:
    def __init__(self):
        self.interrupt = asyncio.Event()
        self.detected_at = 0.
        self.kind = None
        self.until = 0.
        self.windows = self.non_silent = self.hits = 0
        self.clock = None
        self.status = None
        self.source = None
        self.audio_path = None
        self.cue_hits = {"dodge": 0, "counter": 0}

    async def listen(self, game, on_dodge=None, *, on_cue=None):
        last_hit = {"dodge": -1., "counter": -1.}
        page = game.browser.page
        self.source = page
        next_scan = 0.
        while True:
            tick = asyncio.get_running_loop().time()
            if self.source != page and self.source.is_detached():
                self.source = page
            row = await self.source.evaluate(READ_CUE)
            if row["status"] == "no_live_audio" and getattr(page, "frames", ()) and time.monotonic() >= next_scan:
                next_scan = time.monotonic() + 3
                for frame in page.frames:
                    if frame == getattr(self.source, "main_frame", self.source):
                        continue
                    candidate = await frame.evaluate(READ_CUE)
                    if candidate["status"] == "reading":
                        self.source, row = frame, candidate
                        break
                    await close_reader(frame)
            clock = (row.get("id"), row.get("clock"))
            pcm = row.get("pcm", [])
            if row.get("pcm16"):
                pcm = np.frombuffer(base64.b64decode(row["pcm16"]), dtype="<i2").astype(np.float32) / 32767
            status = row["status"]
            if len(pcm) and clock != self.clock:
                status = "active" if np.max(np.abs(pcm)) > .001 else "silent"
                self.windows += 1
                self.non_silent += int(status == "active")
                now = time.monotonic()
                self.audio_path = row.get("source")
                kind, cue_score, all_scores = matched_cue_details(pcm)
                if (kind and now >= self.until and now - max(last_hit.values()) >= .25
                        and now - last_hit[kind] >= (.3 if kind == "dodge" else .6)):
                    self.kind = kind
                    self.hits += 1
                    self.cue_hits[kind] += 1
                    self.detected_at = now
                    self.until = now + .25
                    self.interrupt.set()
                    last_hit[kind] = now
                    game.ctx.log(
                        f"检测到{'闪避' if kind == 'dodge' else '反击'}提示音（匹配度 {cue_score:.3f}）"
                    )
                    if on_cue is not None:
                        self.until = 0.
                        try:
                            await on_cue(kind, now, cue_score, all_scores)
                        finally:
                            self.interrupt.clear()
                    elif kind == "dodge" and on_dodge:
                        self.until = 0.
                        try:
                            await on_dodge(now)
                        finally:
                            self.interrupt.clear()
            elif len(pcm):
                status = "stalled"
            elif status != "reading":
                self.until = 0.
                self.interrupt.clear()
            if status != self.status:
                game.ctx.log("闪避音轨状态 " + status)
                self.status = status
            self.clock = clock
            await asyncio.sleep(max(.005, .025 - (asyncio.get_running_loop().time() - tick)))
