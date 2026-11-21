<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NCheckbox, NForm, NFormItem, NInput, NModal, NSelect, useMessage } from 'naive-ui'
import { defaults, type Account, type Schedule, type Task } from './api'
import { days, dayLabels, parseTiming, timingCron, scheduleLabel } from './schedule'
import { TIMEZONE_OPTIONS } from './theme'
import { commonTasks } from './taskOptions'
import TaskParameters from './TaskParameters.vue'
const props=defineProps<{accounts:Account[];tasks:Task[];schedule?:Schedule|null;accountId?:string|null;busy:boolean}>()
export type ScheduleBody={account_id:string;task_id:string;params:Record<string,unknown>;cron:string;timezone:string;enabled:boolean}
const emit=defineEmits<{(e:'close'):void;(e:'save',body:ScheduleBody,id?:string):void}>()
const message=useMessage()
const account=ref(props.schedule?.account_id||props.accountId||props.accounts.find(a=>a.enabled)?.id||null)
const taskId=ref(props.schedule?.task_id||'daily_routine')
const task=computed(()=>props.tasks.find(t=>t.id===taskId.value))
const params=ref<Record<string,any>>(props.schedule?{...props.schedule.params}:defaults(task.value))
const timing=ref(parseTiming(props.schedule?.cron||'0 9 * * *'))
const timezone=ref(props.schedule?.timezone||'Asia/Shanghai'),enabled=ref(props.schedule?.enabled??false)
const accountOptions=computed(()=>props.accounts.filter(a=>a.enabled||a.id===props.schedule?.account_id).map(a=>({value:a.id,label:a.name+(a.enabled?'':'（已停用）')})))
const taskOptions=computed(()=>{
  const choices=commonTasks(props.tasks,true)
  if(task.value&&!choices.some(t=>t.id===task.value!.id))choices.push(task.value)
  return choices.map(t=>({label:t.name,value:t.id}))
})
const summary=computed(()=>{try{return scheduleLabel(timingCron(timing.value))}catch{return '请选择星期和时间'}})
const hour=computed({get:()=>Number(timing.value.time.split(':')[0]),set:value=>{timing.value.time=`${String(value).padStart(2,'0')}:${timing.value.time.split(':')[1]}`}})
const minute=computed({get:()=>Number(timing.value.time.split(':')[1]),set:value=>{timing.value.time=`${timing.value.time.split(':')[0]}:${String(value).padStart(2,'0')}`}})
const hours=Array.from({length:24},(_,value)=>({value,label:`${value} 时`}))
const minutes=Array.from({length:60},(_,value)=>({value,label:`${value} 分`}))
function toggleDay(day:string,on:boolean){timing.value.weekdays=on?[...timing.value.weekdays,day]:timing.value.weekdays.filter(d=>d!==day)}
function changeTask(id:string){taskId.value=id;params.value=defaults(task.value)}
function save(){try{if(!account.value)throw new Error('请先选择账号');emit('save',{account_id:account.value,task_id:taskId.value,params:params.value,cron:timingCron(timing.value),timezone:timezone.value,enabled:enabled.value},props.schedule?.id)}catch(e){message.error((e as Error).message)}}
</script>
<template>
  <NModal :show="true" preset="card" :title="schedule?'编辑自动运行':'添加自动运行'" style="width:560px;max-width:94vw" @update:show="value=>{if(!value&&!busy)emit('close')}">
    <NForm class="schedule-editor" :disabled="busy">
      <NFormItem label="账号"><NSelect v-model:value="account" :options="accountOptions" placeholder="选择账号"/></NFormItem>
      <NFormItem label="运行内容"><NSelect :value="taskId" :options="taskOptions" @update:value="changeTask"/></NFormItem>
      <p class="helper">{{taskId==='cloud_time'?'每天访问云游戏官网，触发登录赠时并核对发放提示。无需进入游戏。':taskId==='city_vitality'?'单独运行店长特供清都市活力，使用日常设置中的关卡和运行时限。':'使用这个账号保存的日常设置，自动读取账号状态；周本与体力安排随日常执行。'}}</p>
      <NAlert v-if="!task?.schedulable" type="info" style="margin-bottom:16px">此任务已改为手动运行，请改选日常或云时长签到。</NAlert>
      <div v-if="timing.frequency!=='custom'" class="daily-time"><label>{{timing.frequency==='daily'?'每天几点开始':'运行时间'}}</label><div class="time-selects"><NSelect v-model:value="hour" filterable :options="hours" aria-label="运行小时"/><span>:</span><NSelect v-model:value="minute" filterable :options="minutes" aria-label="运行分钟"/></div><div class="quick-times"><NButton v-for="time in ['07:00','09:00','12:00','20:00']" :key="time" size="small" :type="timing.time===time?'primary':'default'" secondary @click="timing.time=time">{{time}}</NButton></div></div>
      <div v-else class="legacy-rule"><p>已保留这个计划原来的时间安排。</p><NButton secondary type="primary" style="margin:12px 0" @click="timing.frequency='daily'">改为每天定时</NButton></div>
      <details class="date-options" :open="timing.frequency==='weekly'||timing.frequency==='workdays'"><summary>调整执行日期（可选）</summary><NSelect v-model:value="timing.frequency" :options="[{value:'daily',label:'每天'},{value:'workdays',label:'周一至周五'},{value:'weekly',label:'每周指定日期'}]"/><div v-if="timing.frequency==='weekly'" class="days"><NCheckbox v-for="(day,i) in days" :key="day" :checked="timing.weekdays.includes(day)" @update:checked="toggleDay(day,$event)">{{dayLabels[i]}}</NCheckbox></div></details>
      <NAlert type="info" :show-icon="false">{{summary}} · {{timezone}}</NAlert>
      <details class="timezone"><summary>高级时间设置</summary><NFormItem label="时区" style="margin-top:12px"><NSelect v-model:value="timezone" filterable tag :options="TIMEZONE_OPTIONS"/></NFormItem><NFormItem v-if="timing.frequency==='custom'" label="原有 Cron 规则"><NInput v-model:value="timing.custom"/></NFormItem></details>
      <TaskParameters v-model="params" :task="task"/>
      <NCheckbox v-model:checked="enabled">启用自动运行</NCheckbox>
      <p class="helper">多个账号依次执行；同一账号仍在运行时，不会重复加入队列。</p>
    </NForm>
    <NButton type="primary" block :loading="busy" :disabled="!account||!task?.schedulable" @click="save">保存计划</NButton>
  </NModal>
</template>
<style scoped>.days{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}.daily-time{background:var(--surface-muted);border:1px solid var(--border);border-radius:12px;padding:18px;margin:16px 0}.daily-time>label{font-size:13px;font-weight:600;color:var(--text-secondary)}.time-selects{display:flex;align-items:center;gap:12px;margin:14px 0}.time-selects .n-select{flex:1;min-width:0}.time-selects>span{font-size:22px;color:var(--muted)}.quick-times{display:flex;flex-wrap:wrap;gap:8px}.timezone,.date-options{margin:16px 0;font-size:13px;color:var(--text-secondary)}summary{cursor:pointer}.date-options>summary{margin-bottom:12px}.legacy-rule{font-size:13px;color:var(--muted)}</style>
