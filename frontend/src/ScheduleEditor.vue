<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NCheckbox, NForm, NFormItem, NInput, NModal, NSelect, useMessage } from 'naive-ui'
import { defaults, type Account, type Schedule, type Task } from './api'
import { days, dayLabels, parseTiming, timingCron, scheduleLabel } from './schedule'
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
function toggleDay(day:string,on:boolean){timing.value.weekdays=on?[...timing.value.weekdays,day]:timing.value.weekdays.filter(d=>d!==day)}
function changeTask(id:string){taskId.value=id;params.value=defaults(task.value)}
function save(){try{if(!account.value)throw new Error('请先选择账号');emit('save',{account_id:account.value,task_id:taskId.value,params:params.value,cron:timingCron(timing.value),timezone:timezone.value,enabled:enabled.value},props.schedule?.id)}catch(e){message.error((e as Error).message)}}
</script>
<template>
  <NModal :show="true" preset="card" :title="schedule?'编辑自动运行':'添加自动运行'" style="width:560px;max-width:94vw" @update:show="value=>{if(!value&&!busy)emit('close')}">
    <NForm class="schedule-editor" :disabled="busy">
      <NFormItem label="账号"><NSelect v-model:value="account" :options="accountOptions" placeholder="选择账号"/></NFormItem>
      <NFormItem label="运行内容"><NSelect :value="taskId" :options="taskOptions" @update:value="changeTask"/></NFormItem>
      <p class="helper">日常任务按该账号勾选的步骤依次执行，之后修改日常设置也会用于下次自动运行。</p>
      <NFormItem label="重复"><NSelect v-model:value="timing.frequency" :options="[{value:'daily',label:'每天'},{value:'workdays',label:'周一至周五'},{value:'weekly',label:'每周指定日期'},{value:'custom',label:'自定义时间规则（高级）'}]"/></NFormItem>
      <div v-if="timing.frequency==='weekly'" class="days"><NCheckbox v-for="(day,i) in days" :key="day" :checked="timing.weekdays.includes(day)" @update:checked="toggleDay(day,$event)">{{dayLabels[i]}}</NCheckbox></div>
      <NFormItem v-if="timing.frequency!=='custom'" label="运行时间"><input v-model="timing.time" type="time" aria-label="运行时间" class="time-input" :disabled="busy"/></NFormItem>
      <NFormItem v-else label="Cron（分 时 日 月 周）"><NInput v-model:value="timing.custom" placeholder="0 9 * * *"/></NFormItem>
      <NAlert type="info" :show-icon="false">{{summary}} · {{timezone}}</NAlert>
      <details class="timezone"><summary>时区设置</summary><NInput v-model:value="timezone" placeholder="Asia/Shanghai" style="margin-top:12px"/></details>
      <TaskParameters v-model="params" :task="task"/>
      <NCheckbox v-model:checked="enabled">启用自动运行</NCheckbox>
      <p class="helper">多个账号依次执行；同一账号仍在运行时，不会重复加入队列。</p>
    </NForm>
    <NButton type="primary" block :loading="busy" :disabled="!account" @click="save">保存计划</NButton>
  </NModal>
</template>
<style scoped>.days{display:flex;gap:12px;flex-wrap:wrap;margin:0 0 22px}.time-input{font:inherit;min-width:150px;padding:8px 12px;border:1px solid #d9dee5;border-radius:6px;color:#334155;background:white}.timezone{margin:16px 0;font-size:13px;color:#667181}.timezone summary{cursor:pointer}</style>
