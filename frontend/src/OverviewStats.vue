<script setup lang="ts">
import { computed } from 'vue'
import type { Account, Run, Schedule, Task } from './api'
const props=defineProps<{accounts:Account[];runs:Run[];schedules:Schedule[];tasks:Task[]}>()
const emit=defineEmits<{(e:'schedules'):void}>()
const daily=computed(()=>props.runs.filter(r=>['daily_routine','routine_plan'].includes(r.task_id)&&new Date(r.created_at*1000).toDateString()===new Date().toDateString()))
const completed=computed(()=>daily.value.filter(r=>r.status==='succeeded').length)
const active=computed(()=>props.runs.find(r=>r.status==='running'))
const queued=computed(()=>props.runs.filter(r=>r.status==='queued').length)
const next=computed(()=>props.schedules.filter(s=>s.enabled&&s.next_run_at).sort((a,b)=>a.next_run_at!-b.next_run_at!)[0])
const nextTime=computed(()=>next.value?new Intl.DateTimeFormat('zh-CN',{timeZone:next.value.timezone,hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(next.value.next_run_at!*1000)):'未开启')
const nextDate=computed(()=>next.value?new Intl.DateTimeFormat('zh-CN',{timeZone:next.value.timezone,month:'long',day:'numeric'}).format(new Date(next.value.next_run_at!*1000)):'选择每天几点运行')
function taskName(id:string){return props.tasks.find(t=>t.id===id)?.name||'任务'}
</script>
<template>
  <div class="overview-stats">
    <article class="metric-card"><span class="metric-label">今日日常</span><div class="metric-value">{{completed}}<span>次完成</span></div><p>{{daily.length?`今天运行了 ${daily.length} 次日常`:'今天还没有运行日常'}}</p></article>
    <article class="metric-card"><span class="metric-label">助手状态 <i :class="{working:active}"/></span><div class="metric-value words">{{active?'执行中':queued?'等待执行':'空闲中'}}</div><p>{{active?taskName(active.task_id):queued?`${queued} 项任务等待执行`:'准备好就可以开始日常'}}</p></article>
    <button class="metric-card schedule-card" @click="emit('schedules')"><span class="metric-label">下次自动运行 <span aria-hidden="true">↗</span></span><div class="metric-value words">{{nextTime}}</div><p>{{nextDate}}{{next?` · ${taskName(next.task_id)}`:''}}</p></button>
    <article class="metric-card"><span class="metric-label">我的账号</span><div class="metric-value">{{accounts.length}}<span>个账号</span></div><p>{{accounts.length?`${accounts.filter(a=>a.auth_status==='ready'&&a.enabled).length} 个已登录并启用`:'添加账号，保存独立登录状态'}}</p></article>
  </div>
</template>
<style scoped>
.overview-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-bottom:24px}.metric-card{text-align:left;background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:20px 22px;min-width:0;color:var(--text);box-shadow:var(--shadow-card)}.metric-label{display:flex;align-items:center;justify-content:space-between;font-size:13px;color:var(--muted)}.metric-value{display:flex;align-items:baseline;gap:9px;margin:16px 0 10px;font-size:32px;font-weight:650;line-height:1.15;letter-spacing:-.6px;color:var(--text)}.metric-value span{font-size:12px;font-weight:400;letter-spacing:0;color:var(--muted)}.metric-value.words{font-size:26px;letter-spacing:0}.metric-card p{font-size:12px;line-height:1.6;color:var(--muted)}.metric-label i{width:7px;height:7px;border-radius:50%;background:var(--border-strong)}.metric-label i.working{background:#10b981}.schedule-card:hover{border-color:var(--accent-border);background:var(--surface-muted)}.schedule-card:focus-visible{outline:2px solid var(--accent);outline-offset:2px}@media(max-width:1100px){.overview-stats{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:500px){.overview-stats{gap:10px}.metric-card{padding:16px}.metric-value{font-size:28px;gap:6px}.metric-value.words{font-size:22px}.metric-value span{font-size:11px}}
</style>
