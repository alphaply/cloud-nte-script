<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { NButton } from 'naive-ui'
import { apiPath, shareId } from './api'
import { useHeistHandoff } from './useHeistHandoff'
const props = defineProps<{runId:string;controlSupported:boolean}>()
const canvas = ref<HTMLCanvasElement>()
const hasFrame = ref(false), viewing = ref(true), status = ref('正在连接实时画面')
const expanded = ref(false), fps = ref(0)
const {state, manual, connected, disconnected, connect, close, input, keyboard, release, send} = useHeistHandoff(props.runId)
let frameTag = '', measured = performance.now(), frames = 0, lastPoint = 0
let cameraX = 0, cameraY = 0
const controlLabel = computed(() => {
  if (!props.controlSupported) return '后台需更新并重启'
  if (!connected.value) return disconnected.value ? '控制服务未连接' : '正在连接控制'
  if (state.value.occupied && !state.value.mine) return '其他窗口正在接管'
  return ({unavailable:'此阶段仅可观看', running:'暂停并接管', pending:'等待当前组合键松开',
    checking:'正在核对游戏画面', paused:state.value.mine?'确认站位并继续本阶段':'接管已暂停的任务'} as Record<string,string>)[state.value.state]
})
function toggleControl() {
  if (!hasFrame.value || !viewing.value) return
  if (manual.value) { release(); send('resume') }
  else send('take')
}
async function expand(value:boolean) {
  expanded.value = value
  if (value) { viewing.value = true; if(props.controlSupported)connect(); refresh(); await nextTick(); canvas.value?.focus() }
  else close()
}
watch(manual, async value => { if (value) { await nextTick(); canvas.value?.focus() } })
function coords(e:PointerEvent) {
  const r = canvas.value!.getBoundingClientRect()
  return {x:Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)), y:Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))}
}
function pointer(e:PointerEvent) {
  if (!manual.value) return
  if (e.type === 'pointermove') {
    const locked = document.pointerLockElement === canvas.value
    if (locked) {cameraX+=e.movementX;cameraY+=e.movementY}
    if (performance.now()-lastPoint<70) return
    lastPoint=performance.now()
    if (locked) {
      input('move',{dx:Math.max(-1000,Math.min(1000,cameraX)),dy:Math.max(-1000,Math.min(1000,cameraY))})
      cameraX=cameraY=0
    } else input('pointer_move',coords(e))
  } else if (e.button === 0) {
    e.preventDefault()
    if (e.type==='pointerdown') {canvas.value?.focus(); canvas.value?.setPointerCapture(e.pointerId)}
    input(e.type==='pointerdown'?'pointer_down':'pointer_up',coords(e))
  }
}
async function lockCamera() {
  try {await canvas.value?.requestPointerLock()} catch {status.value='浏览器未开启鼠标转向'}
}
function visibility() {
  if(document.hidden && expanded.value) void expand(false)
  refresh()
}
function blur() { release(); if (state.value.mine) send('drop') }
let generation = 0, request:AbortController|undefined
let timer:ReturnType<typeof setTimeout>|undefined, paint = 0
function stop() {
  generation++
  request?.abort()
  clearTimeout(timer)
  cancelAnimationFrame(paint)
}
async function pull(id:number) {
  if (id!==generation || document.hidden || !viewing.value) return
  const start=performance.now(), controller=new AbortController()
  request=controller
  const warn=setTimeout(()=>{if(id===generation)status.value='画面延迟，等待新帧'},1500)
  const timeout=setTimeout(()=>controller.abort(),5000)
  let delay=42
  try {
    const res=await fetch(apiPath('/runs/'+props.runId+'/preview'),{signal:controller.signal,cache:'no-store',headers:frameTag?{'If-None-Match':frameTag}:{}})
    if (res.status===304) {if(performance.now()-measured>1500){ fps.value=0; frames=0; measured=performance.now() };return}
    if (!res.ok || res.status===204) throw new Error('画面暂未就绪')
    const bitmap=await createImageBitmap(await res.blob())
    try {
      if(id!==generation || !canvas.value) return
      const screen=canvas.value
      if(screen.width!==bitmap.width || screen.height!==bitmap.height){screen.width=bitmap.width;screen.height=bitmap.height}
      screen.style.setProperty('--frame-ratio',String(bitmap.width/bitmap.height))
      screen.getContext('2d')!.drawImage(bitmap,0,0)
      frameTag=res.headers.get('ETag')||''
      hasFrame.value=true
      frames++
      const now=performance.now()
      if(now-measured>=1000){fps.value=Math.round(frames*1000/(now-measured)); frames=0; measured=now}
      status.value=manual.value?'可操控':'只读观看'
    } finally {bitmap.close()}
  } catch {
    if(id===generation)status.value=hasFrame.value?'画面延迟，保留上一帧':'正在等待实时画面'
    delay=750
  } finally {
    clearTimeout(warn);clearTimeout(timeout)
    if(id===generation)paint=requestAnimationFrame(()=>{timer=setTimeout(()=>void pull(id),Math.max(0,delay-(performance.now()-start)))})
  }
}
function refresh() {
  stop()
  if(viewing.value && !document.hidden)void pull(generation)
  else status.value='画面已暂停'
}
onMounted(()=>{document.addEventListener('visibilitychange',visibility);window.addEventListener('blur',blur);refresh()})
onBeforeUnmount(()=>{document.removeEventListener('visibilitychange',visibility);window.removeEventListener('blur',blur);close();stop()})
</script>
<template>
<Teleport to="body" :disabled="!expanded">
<section class="game-preview" :class="{expanded}" :role="expanded?'dialog':undefined" :aria-modal="expanded||undefined" aria-label="云游戏实时画面">
  <div class="live-toolbar">
    <span role="status">{{status}}<template v-if="hasFrame && viewing"> · {{fps}} 帧/秒</template></span>
    <NButton v-if="expanded && !shareId" size="small" :disabled="!viewing || !hasFrame || !connected || state.state==='unavailable' || state.state==='pending' || state.state==='checking' || (state.occupied && !state.mine)" @click="toggleControl">{{controlLabel}}</NButton>
    <NButton v-if="manual" size="small" @click="lockCamera">鼠标转向</NButton>
    <NButton v-if="!state.mine" size="small" @click="viewing=!viewing;refresh()">{{viewing?'暂停观看':'恢复观看'}}</NButton>
    <NButton size="small" @click="expand(!expanded)">{{expanded?'收起画面':'放大画面'}}</NButton>
  </div>
  <p v-if="expanded && state.segment" class="stage" role="status">{{state.segment}}
    <template v-if="manual"> · 任务已暂停。点击画面使用键鼠，交还前请恢复站位、视角和角色。游戏倒计时继续。</template>
    <template v-else-if="state.state==='paused'"> · 已暂停，等待接管</template>
    <span v-if="state.reason"> · {{state.reason}}</span>
  </p>
  <div class="preview-screen"><canvas ref="canvas" v-show="hasFrame" tabindex="0" aria-label="云游戏画面"
    @keydown="keyboard" @keyup="keyboard" @blur="release" @contextmenu.prevent
    @pointerdown="pointer" @pointermove="pointer" @pointerup="pointer" @pointercancel="release"
    @wheel="e=>{if(manual){e.preventDefault();input('wheel',{dx:Math.max(-1000,Math.min(1000,e.deltaX)),dy:Math.max(-1000,Math.min(1000,e.deltaY))})}}"></canvas>
    <span v-if="!hasFrame">等待画面</span></div>
</section></Teleport>
</template>
<style scoped>
.game-preview.expanded{position:fixed;inset:0;z-index:9999;display:flex;flex-direction:column;padding:12px;background:#10151d;color:#edf3fa;box-sizing:border-box}
.expanded .live-toolbar{flex-wrap:wrap;gap:10px;background:#f5f7f8;color:#203333;padding:8px 12px;border-radius:6px}
.stage{margin:6px 0;font-size:14px}
.preview-screen{aspect-ratio:16/9;background:#141a25;color:#dce2ec;display:grid;place-items:center;border-radius:9px;overflow:hidden;container-type:size}
.preview-screen canvas{display:block;width:100%;height:auto;touch-action:none}
.expanded .preview-screen{flex:1;min-height:0;aspect-ratio:auto}
.expanded canvas{width:min(100cqw,calc(100cqh * var(--frame-ratio,1.77778)));height:auto}
.expanded canvas:focus{outline:none}
</style>
