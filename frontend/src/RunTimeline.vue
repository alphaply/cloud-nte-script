<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { type RunEvent } from './api'
import { diagnosticEvent } from './runPresentation'
import EventFields from './EventFields.vue'
const props=defineProps<{events:RunEvent[];diagnostic:boolean;visible:boolean}>()
const entries=computed(()=>props.events.filter(e=>diagnosticEvent(e)===props.diagnostic))
const list=ref<HTMLElement>()
let following=true
function scrolled(){
  const el=list.value
  if(el && props.visible) following=el.scrollHeight-el.scrollTop-el.clientHeight<=40
}
watch([()=>entries.value.at(-1)?.id,()=>props.visible],async()=>{
  if(!props.visible || !following)return
  await nextTick()
  if(list.value && props.visible && following) list.value.scrollTop=list.value.scrollHeight
},{immediate:true})
</script>
<template>
  <div ref="list" class="stage-list" @scroll="scrolled">
    <div v-for="event in entries" :key="event.id" :class="['stage-line',event.level]">
      <time>{{new Date(event.created_at*1000).toLocaleTimeString('zh-CN',{hour12:false})}}</time><span>{{event.message}}</span>
      <details v-if="Object.keys(event.details).length"><summary>详细记录</summary><EventFields :value="event.details"/></details>
    </div><p v-if="!entries.length" class="helper">{{diagnostic?'暂无诊断条目':'暂无执行日志'}}</p>
  </div>
</template>
<style scoped>
.run-timeline{margin-top:20px}.stage-heading{display:flex;justify-content:space-between;gap:18px;align-items:center;padding:16px 18px;background:#f2f6fa;border:1px solid #dce5ed;border-radius:10px}.stage-heading small,.stage-heading b{display:block}.stage-heading small,.stage-heading>span{color:#6a7079}.stage-heading b{margin-top:4px;font-size:16px}.stage-heading>span{flex-shrink:0}.stage-list{max-height:360px;overflow:auto}.stage-line{display:grid;grid-template-columns:75px minmax(0,1fr);gap:5px 10px;padding:10px 0;border-bottom:1px solid #e9edf1;font-size:13px}.stage-line time{color:#7c8490;font-variant-numeric:tabular-nums}.stage-line.warning>span{color:#9a660b}.stage-line.error>span{color:#b83d40}.stage-line details,.stage-line pre{grid-column:2}.stage-line summary{color:#78818e;font-size:12px;cursor:pointer}.stage-line pre{overflow:auto;max-height:250px;margin:8px 0;background:#f4f5f7;border-radius:6px;padding:12px;font-size:12px}.diagnostic-log{margin-top:16px}.diagnostic-log>summary{color:#677381;cursor:pointer}.diagnostic-log[open]{max-height:400px;overflow:auto}@media(max-width:600px){.stage-heading{align-items:flex-start;flex-direction:column;gap:8px}}
</style>
