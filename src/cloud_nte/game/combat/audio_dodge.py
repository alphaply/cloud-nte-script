"""Observe decoded remote game audio without changing playback or requesting capture."""
from __future__ import annotations

import asyncio
import base64
import time
import wave
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

CUE_TTL = 0.25
SAME_ONSET_MS = 150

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
 const audible = pcm => pcm.some(v => Math.abs(v) > .001);
 let s = window.__nteAudioReader;
 let track = s && tracks.includes(s.track) && live(s.track) ? s.track : tracks.find(live);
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
 if (s && s.track !== track) {await s.ctx.close(); delete window.__nteAudioReader; s=null;}
 if (!track) {
   const output = window.__nteOutput?.read();
   if (output) return output;
 } else if (!s) window.__nteOutput?.stop();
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
   s=window.__nteAudioReader={ctx,node,src,track,sink,nextProbe:0};
 }
 if (s.ctx.state !== 'running') return {status:s.ctx.state,tracks:tracks.length};
 const now = s.ctx.currentTime;
 if (s.useOutput) {
   const output = window.__nteOutput?.read();
   if (output && audible(output.pcm)) s.lastOutput = now;
   if (output && now - s.lastOutput < .8) return output;
   window.__nteOutput?.stop();
   s.useOutput = false;
   s.silentSince = null;
 }
 const buf=new Float32Array(s.node.fftSize);
 s.node.getFloatTimeDomainData(buf);
 let pcm = buf.subarray(-3200);
 // A live unmuted track can be a silent placeholder. Never unmute or stop
 // SDK tracks. Probe only after sustained silence and only inside this read.
 if (audible(pcm)) s.silentSince = null;
 else s.silentSince ??= now;
 if (s.probe && (s.silentSince === null || now > s.probe.until)) {
   s.probe.src?.disconnect(); s.probe.node?.disconnect();
   window.__nteOutput?.stop();
   s.probe = null;
 }
 if (s.silentSince !== null && now - s.silentSince >= .65 && now >= s.nextProbe) {
   s.nextProbe = now + 2;
   const p = s.probe = {until:now+.4, track:tracks.find(t=>t!==track && live(t))};
   if (p.track) {
     p.node=s.ctx.createAnalyser(); p.node.fftSize=8192;
     p.src=s.ctx.createMediaStreamSource(new MediaStream([p.track]));
     p.src.connect(p.node);p.node.connect(s.sink);
   }
 }
 let reason;
 if (s.probe) {
   const p=s.probe, output=window.__nteOutput?.read();
   if (output && audible(output.pcm)) {
     if (p.id === output.id && output.clock > p.clock) {
       p.src?.disconnect(); p.node?.disconnect(); s.probe=null;
       s.useOutput=true; s.lastOutput=now;
       return {...output,reason:'silent_track'};
     }
     p.id=output.id; p.clock=output.clock;
   }
   if (p.node && tracks.includes(p.track) && live(p.track)) {
     const alternate=new Float32Array(p.node.fftSize);
     p.node.getFloatTimeDomainData(alternate);
     if (audible(alternate.subarray(-3200))) {
       if (p.activeAt < now) {
         s.src.disconnect();s.node.disconnect();window.__nteOutput?.stop();
         s.src=p.src;s.node=p.node;track=s.track=p.track;s.probe=null;s.silentSince=null;
         pcm=alternate.subarray(-3200);reason='silent_track';source='media_stream';
       }
       p.activeAt=now;
     }
   }
 }
 const path = source !== 'media_stream' ? source :
   (window.__nteRemoteAudio?.has(track) ? 'rtc_track' : 'element_stream');
 return {status:'reading',source,path,clock:now,rate:s.ctx.sampleRate,reason,
         id:track.id,pcm:Array.from(pcm)};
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


class CueScores(dict):
    """Keep the best alignment from the same two correlations used to score each window."""

    def __init__(self):
        super().__init__()
        self.peaks = {}


def cue_scores(pcm):
    window = np.asarray(pcm, np.float32).ravel()[-3200:]
    if len(window) < 3200 or np.max(np.abs(window)) < .001:
        return {"dodge": 0., "counter": 0.}
    window = normalized_highpass(window).reshape(-1, 1)
    scores = CueScores()
    for kind in ("dodge", "counter"):
        ref = cue_reference(kind)
        corr = cv2.matchTemplate(ref, window, cv2.TM_CCORR)
        peak = int(corr.argmax())
        scores.peaks[kind] = peak
        scores[kind] = float(corr[peak, 0] / (len(ref) - 3199))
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


@dataclass(frozen=True)
class AudioCue:
    kind: str
    at: float
    score: float
    scores: dict[str, float]


class CueExecutor:
    """One in-flight action and at most one pending cue, on the same event loop."""

    def __init__(self, interrupt, on_cue, on_dodge, trace=None):
        self.interrupt = interrupt
        self.on_cue, self.on_dodge = on_cue, on_dodge
        self.trace = trace
        self.worker = self.pending = None
        self.expired = 0

    def check(self):
        if self.worker is not None and self.worker.done():
            worker, self.worker = self.worker, None
            worker.result()
        if self.pending and asyncio.get_running_loop().time() >= self.pending[1]:
            self._expire(self.pending[0])
            self.pending = None

    def offer(self, cue):
        if not self.on_cue and not (self.on_dodge and cue.kind == "dodge"):
            return
        self.check()
        now = asyncio.get_running_loop().time()
        if self.pending:
            previous, _ = self.pending
            if previous.kind == "dodge" and cue.kind != "dodge":
                if self.trace:
                    self.trace.update(cue.at, "lower_priority")
                return
            if self.trace:
                self.trace.update(previous.at, "replaced")
        self.pending = cue, now + CUE_TTL
        self.interrupt.set()
        if self.worker is None:
            self.worker = asyncio.create_task(self._drain())

    def _expire(self, cue):
        self.expired += 1
        if self.trace:
            self.trace.update(cue.at, "expired_in_queue")

    async def _drain(self):
        cue = None
        try:
            while self.pending:
                (cue, deadline), self.pending = self.pending, None
                if asyncio.get_running_loop().time() >= deadline:
                    self._expire(cue)
                elif self.on_cue:
                    await self.on_cue(cue.kind, cue.at, cue.score, cue.scores)
                else:
                    await self.on_dodge(cue.at)
        except asyncio.CancelledError:
            if self.trace and cue:
                self.trace.update(cue.at, "cancelled")
            raise
        finally:
            self.interrupt.clear()

    async def clear(self):
        if self.pending and self.trace:
            self.trace.update(self.pending[0].at, "cancelled")
        self.pending = None
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.cancel()
            # execute_input releases any keys already down before it propagates cancellation.
            await asyncio.gather(worker, return_exceptions=True)
            if not worker.cancelled():
                worker.result()
        self.interrupt.clear()


class AudioDodge:
    def __init__(self):
        self.interrupt = asyncio.Event()
        self.detected_at = 0.
        self.kind = None
        self.windows = self.non_silent = self.hits = 0
        self.clock = None
        self.status = None
        self.source = None
        self.audio_path = None
        self.cue_hits = {"dodge": 0, "counter": 0}
        self.reader = self.duplicates = 0
        self.trace = self.executor = None
        self.blocked = None
        self.last_hit = {"dodge": -1., "counter": -1.}
        self.last_onset = {}

    def _match(self, pcm, clock):
        kind, score, scores = matched_cue_details(pcm)
        now = time.monotonic()
        if (not kind or now - max(self.last_hit.values()) < CUE_TTL
                or now - self.last_hit[kind] < (.3 if kind == "dodge" else .6)):
            return None
        # With 1,600 samples of left padding, the best match starts at j-1600
        # in the reference. Only compare origins on the same advancing audio clock.
        peak = getattr(scores, "peaks", {}).get(kind)
        onset = clock * 1000 - (1600 + peak) / 16 if peak is not None else None
        duplicate = (onset is not None and kind in self.last_onset
                     and abs(onset - self.last_onset[kind]) < SAME_ONSET_MS)
        if self.trace:
            self.trace.hit(kind, now, score, peak, onset, "duplicate" if duplicate else "detected")
        if duplicate:
            self.duplicates += 1
            return None
        if onset is not None:
            self.last_onset[kind] = onset
        self.last_hit[kind] = now
        self.kind, self.detected_at = kind, now
        self.hits += 1
        self.cue_hits[kind] += 1
        return AudioCue(kind, now, score, scores)

    async def _invalidate(self):
        self.clock = None
        self.last_onset.clear()
        await self.executor.clear()

    async def listen(self, game, on_dodge=None, *, on_cue=None):
        self.executor = CueExecutor(self.interrupt, on_cue, on_dodge, self.trace)
        try:
            await self._sample(game)
        finally:
            await self._invalidate()

    async def _sample(self, game):
        page = game.browser.page
        self.source = page
        next_scan = last_advance = 0.
        loop = asyncio.get_running_loop()
        cancelled = getattr(game.ctx, "cancel_requested", None)
        while True:
            self.executor.check()
            if cancelled and cancelled():
                raise asyncio.CancelledError
            if self.interrupt.is_set() and self.blocked and self.blocked():
                await self.executor.clear()
            tick = loop.time()
            if self.source != page and self.source.is_detached():
                await self._invalidate()
                self.source = page
            row = await self.source.evaluate(READ_CUE)
            if row["status"] != "reading" and self.clock is not None:
                await self._invalidate()
            if row["status"] == "no_live_audio" and getattr(page, "frames", ()) and tick >= next_scan:
                next_scan = tick + 3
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
                last_advance = tick
                if self.clock and (clock[0] != self.clock[0] or clock[1] < self.clock[1]):
                    await self._invalidate()
                if self.clock is None:
                    self.reader += 1
                self.clock = clock
                status = "active" if np.max(np.abs(pcm)) > .001 else "silent"
                self.windows += 1
                self.non_silent += int(status == "active")
                if self.trace:
                    self.trace.window(row, self.reader, status == "silent", time.monotonic())
                self.audio_path = row.get("source")
                cue = self._match(pcm, clock[1])
                if cue:
                    game.ctx.log(
                        f"检测到{'闪避' if cue.kind == 'dodge' else '反击'}提示音（匹配度 {cue.score:.3f}）"
                    )
                    self.executor.offer(cue)
            elif len(pcm):
                status = "stalled"
                if tick - last_advance > .1 and self.interrupt.is_set():
                    await self.executor.clear()
            if status != self.status:
                game.ctx.log("闪避音轨状态 " + status)
                self.status = status
            await asyncio.sleep(max(.005, .025 - (loop.time() - tick)))
