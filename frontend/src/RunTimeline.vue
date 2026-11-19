<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { statusLabels, type Run, type RunEvent } from './api'
import { diagnosticEvent, durationLabel } from './runPresentation'
import EventFields from './EventFields.vue'
const props = defineProps<{ run: Run; events: RunEvent[] }>()
const milestones = computed(() => props.events.filter(event => !diagnosticEvent(event)))
const diagnostics = computed(() => props.events.filter(diagnosticEvent))
const latestPhase = computed(() => [...props.events].reverse().find(event => event.details.task_phase))
const modulePhase = computed(() => [...props.events].reverse().find(event => (event.details.task_phase as any)?.phase === 'step_started')?.details.task_phase as {index?:number;total?:number;name?:string}|undefined)
const list=ref<HTMLElement>()
watch(()=>milestones.value.at(-1)?.id,async()=>{
  const el=list.value
  if(!el || el.scrollHeight-el.scrollTop-el.clientHeight>40)return
  await nextTick()
  el.scrollTop=el.scrollHeight
},{flush:'pre'})
const elapsed = computed(() => props.run.started_at == null ? null : (props.run.finished_at ?? Date.now()/1000) - props.run.started_at)
const currentStage = computed(() => {
  if (props.run.status !== 'running') return statusLabels[props.run.status] || props.run.status
  return latestPhase.value?.message || milestones.value.at(-1)?.message || '正在准备执行'
})
</script>
<template>
  <section class="run-timeline">
    <div class="stage-heading" role="status"><div><small v-if="run.status==='running' && modulePhase?.index">第 {{modulePhase.index}} / {{modulePhase.total}} 项 · {{modulePhase.name}}</small><small v-else>{{run.status==='running'?'当前进度':'执行状态'}}</small><b>{{currentStage}}</b></div><span v-if="elapsed!=null">{{run.status==='running'?'已运行':'总用时'}} {{durationLabel(elapsed)}}</span></div>
    <h3>阶段与结果</h3>
    <div ref="list" class="stage-list"><div v-for="event in milestones" :key="event.id" :class="['stage-line',event.level]"><time>{{new Date(event.created_at*1000).toLocaleTimeString('zh-CN',{hour12:false})}}</time><span>{{event.message}}</span><details v-if="Object.keys(event.details).length"><summary>详细记录</summary><EventFields :value="event.details"/></details></div><p v-if="!milestones.length" class="helper">等待任务开始…</p></div>
    <details v-if="diagnostics.length" class="diagnostic-log"><summary>诊断日志 · 最近 {{diagnostics.length}} 条</summary><p class="helper">包括取帧、OCR 与具体输入，仅在排查问题时展开。</p><div v-for="event in diagnostics" :key="event.id" class="stage-line"><time>{{new Date(event.created_at*1000).toLocaleTimeString('zh-CN',{hour12:false})}}</time><span>{{event.message}}</span><details v-if="Object.keys(event.details).length"><summary>查看诊断字段</summary><EventFields :value="event.details"/></details></div></details>
  </section>
</template>
<style scoped>
.run-timeline{margin-top:20px}.stage-heading{display:flex;justify-content:space-between;gap:18px;align-items:center;padding:16px 18px;background:#f2f6fa;border:1px solid #dce5ed;border-radius:10px}.stage-heading small,.stage-heading b{display:block}.stage-heading small,.stage-heading>span{color:#6a7079}.stage-heading b{margin-top:4px;font-size:16px}.stage-heading>span{flex-shrink:0}.stage-list{max-height:360px;overflow:auto}.stage-line{display:grid;grid-template-columns:75px minmax(0,1fr);gap:5px 10px;padding:10px 0;border-bottom:1px solid #e9edf1;font-size:13px}.stage-line time{color:#7c8490;font-variant-numeric:tabular-nums}.stage-line.warning>span{color:#9a660b}.stage-line.error>span{color:#b83d40}.stage-line details,.stage-line pre{grid-column:2}.stage-line summary{color:#78818e;font-size:12px;cursor:pointer}.stage-line pre{overflow:auto;max-height:250px;margin:8px 0;background:#f4f5f7;border-radius:6px;padding:12px;font-size:12px}.diagnostic-log{margin-top:16px}.diagnostic-log>summary{color:#677381;cursor:pointer}.diagnostic-log[open]{max-height:400px;overflow:auto}@media(max-width:600px){.stage-heading{align-items:flex-start;flex-direction:column;gap:8px}}
</style>
