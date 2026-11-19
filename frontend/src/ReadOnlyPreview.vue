<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { NButton } from 'naive-ui'
import { apiPath } from './api'
const props = defineProps<{runId:string}>()
const canvas = ref<HTMLCanvasElement>()
const hasFrame = ref(false), viewing = ref(true), status = ref('正在连接实时画面')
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
  let delay=200
  try {
    const res=await fetch(apiPath('/runs/'+props.runId+'/preview'),{signal:controller.signal,cache:'no-store'})
    if (!res.ok || res.status===204) throw new Error('画面暂未就绪')
    const bitmap=await createImageBitmap(await res.blob())
    try {
      if(id!==generation || !canvas.value) return
      const screen=canvas.value
      if(screen.width!==bitmap.width || screen.height!==bitmap.height){screen.width=bitmap.width;screen.height=bitmap.height}
      screen.getContext('2d')!.drawImage(bitmap,0,0)
      hasFrame.value=true
      status.value='只读观看 · 实时'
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
onMounted(()=>{document.addEventListener('visibilitychange',refresh);refresh()})
onBeforeUnmount(()=>{document.removeEventListener('visibilitychange',refresh);stop()})
</script>
<template><section><div class="live-toolbar"><span role="status">{{status}}</span>
  <NButton size="small" @click="viewing=!viewing;refresh()">{{viewing?'暂停观看':'恢复观看'}}</NButton></div>
  <div class="preview-screen"><canvas ref="canvas" v-show="hasFrame" aria-label="云游戏只读画面"></canvas><span v-if="!hasFrame">等待画面</span></div></section></template>
<style scoped>.preview-screen{aspect-ratio:16/9;background:#141a25;color:#dce2ec;display:grid;place-items:center;border-radius:9px;overflow:hidden}.preview-screen canvas{width:100%;height:auto;max-height:70vh;object-fit:contain}</style>
