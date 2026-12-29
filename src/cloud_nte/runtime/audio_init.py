"""Browser hooks installed before page scripts, independent of audio recognition."""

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
