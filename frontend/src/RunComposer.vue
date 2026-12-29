<script setup lang="ts">
import { defaultTimeoutMinutes, protectionHint } from './protection'
import ModuleExpiry from './ModuleExpiry.vue'
import { watchModuleExpiry } from './moduleExpiry'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NButton, NEmpty, NInputNumber, NModal, NSelect } from 'naive-ui'
import { api, type Account, type Run } from './api'
import { cloneData, instanceId, type ModuleCatalog, type ModuleInstance } from './plans'
import { moduleSummary, weekdayIn, type WeekSlot, type WeekPlan } from './weekPlan'
import WeekModules from './WeekModules.vue'
import ModuleIcon from './ModuleIcon.vue'
import PresetPicker from './PresetPicker.vue'

const props=defineProps<{accounts:Account[]; accountId:string; previous?:Run}>()
const emit=defineEmits<{close:[]; plan:[id:string]; open:[run:Run]}>()
const options=computed(()=>props.accounts.filter(a=>a.enabled).map(a=>({label:a.name,value:a.id})))
const selected=ref(props.accountId), modules=ref<ModuleInstance[]>([])
const timeoutSeconds=ref<number>()
const week=ref<WeekPlan>(), catalog=ref<ModuleCatalog>(), targets=ref<any>()
watchModuleExpiry(catalog)
const configuredSeconds = computed(() => timeoutSeconds.value ?? (week.value?.default_timeout_minutes ?? defaultTimeoutMinutes) * 60)
const protection = computed(() => protectionHint(modules.value, configuredSeconds.value))
const today=ref(!props.previous)
const shortcuts=[['stamina','清体力'],['bagel','呗果日常'],['overworld_v2','锄大地 v2'],['mail','仅领邮件']]
const slots=computed(()=>week.value?.slots.filter(s=>s.weekday===weekdayIn(week.value!.timezone) && s.enabled)
  .sort((a,b)=>(a.time||'99').localeCompare(b.time||'99')) || [])
async function launch(slot:WeekSlot){
  if(!week.value || sending.value)return
  sending.value=true
  error.value=''
  try{
    const result=await api<Run>('/runs','POST',{account_id:selected.value,task_id:'routine_plan',
      params:{plan_id:week.value.sources[slot.id].plan_id,slot_id:slot.id,week_revision:week.value.revision}})
    emit('open',result)
  }catch(e){error.value=(e as Error).message}finally{sending.value=false}
}
function shortcut(kind:string) {
  if(!week.value || modules.value.length>=50)return
  if(definitions.value[kind]?.fields.length) edit.value={kind}
  else apply(kind, week.value.module_defaults[kind] || {})
}
function fillPreset(items: ModuleInstance[]) {
  if (!week.value || !catalog.value || modules.value.length || sending.value) return
  modules.value = items
  today.value = false
  requestId = instanceId()
}
const definitions=computed(()=>Object.fromEntries((catalog.value?.modules || []).map(m=>[m.kind,m])))
const edit=ref<{item?:ModuleInstance;kind?:string}>(), loading=ref(true), sending=ref(false), error=ref('')
let version=0, requestId=instanceId()
onBeforeUnmount(()=>version++)
watch(selected,load,{immediate:true})
async function load(id:string) {
  const current=++version
  const previousTimeout=props.previous?.account_id===id ? props.previous.params?.timeout_seconds : undefined
  timeoutSeconds.value=typeof previousTimeout==='number' ? previousTimeout : undefined
  modules.value=[];week.value=undefined;edit.value=undefined;error.value='';requestId=instanceId();loading.value=true
  if(!id){loading.value=false;return}
  try {
    const [accountWeek,available,choices,prior]=await Promise.all([
      api<WeekPlan>('/accounts/'+id+'/week-plan'),catalog.value || api<ModuleCatalog>('/modules'),
      targets.value || api('/routine/catalog'),props.previous?.account_id===id ? api<ModuleInstance[]>('/runs/'+props.previous.id+'/modules') : [],
    ])
    if(current!==version)return
    week.value=accountWeek;catalog.value=available;targets.value={...choices as object,accountId:id}
    modules.value=prior.map(m=>({...m,id:instanceId()}))
  } catch(e){if(current===version)error.value=(e as Error).message}
  finally{if(current===version)loading.value=false}
}
function apply(kind:string, params:Record<string,any>) {
  if(edit.value?.item)edit.value.item.params=cloneData(params)
  else {
    const item={id:instanceId(),kind,enabled:true,params:cloneData(params)}
    const firstGame=modules.value.findIndex(m=>m.kind!=='cloud_check')
    if(kind==='cloud_check' && firstGame>=0)modules.value.splice(firstGame,0,item)
    else modules.value.push(item)
  }
  requestId=instanceId();edit.value=undefined
}
function canMove(index:number,delta:number) {
  const other=modules.value[index+delta]
  return !!other && (other.kind==='cloud_check')===(modules.value[index].kind==='cloud_check')
}
function move(index:number,delta:number) {
  if(!canMove(index,delta))return
  const [item]=modules.value.splice(index,1)
  modules.value.splice(index+delta,0,item);requestId=instanceId()
}
function remove(index:number){modules.value.splice(index,1);requestId=instanceId()}
function setTimeoutMinutes(minutes:number|null) {
  timeoutSeconds.value=minutes===null ? undefined : minutes*60
  requestId=instanceId()
}
const runnable=computed(()=>!!week.value && modules.value.length>0 && modules.value.every(m=>definitions.value[m.kind]?.available))
async function run(){
  if(sending.value || !runnable.value)return
  sending.value=true;error.value=''
  try{
    const result=await api<Run>('/runs','POST',{account_id:selected.value,task_id:'routine_plan',
      params:{modules:modules.value,request_id:requestId,timeout_seconds:timeoutSeconds.value}})
    emit('open',result)
  }catch(e){error.value=(e as Error).message}
  finally{sending.value=false}
}
</script>
<template>
  <NModal :show="true" preset="card" title="运行任务" class="run-composer" style="width:min(650px,94vw);max-height:92dvh;overflow:auto" :mask-closable="!sending" :closable="!sending"
    @update:show="value=>{if(!value&&!sending)emit('close')}">
    <label>执行账号<NSelect v-model:value="selected" :options="options" :disabled="sending" aria-label="执行账号"/></label>
    <p v-if="loading" role="status">正在读取模块…</p>
    <p v-if="error" role="alert">{{error}} <NButton v-if="!week" text @click="load(selected)">重试</NButton></p>
    <template v-if="week && catalog">
      <div class="actions">
        <NButton :type="today?'primary':'default'" @click="today=true">按今日计划运行</NButton>
        <NButton :type="!today?'primary':'default'" @click="today=false">临时运行 / 自由组合</NButton>
        <PresetPicker v-if="!modules.length" :key="selected" immediate :week="week" :catalog="catalog"
          :disabled="sending" @fill="fillPreset"/>
      </div>
      <template v-if="today">
        <p class="helper">按账号时区 {{week.timezone}} 显示。立即执行不会取消后续定时任务。</p>
        <NEmpty v-if="!slots.length" description="今天还没有可运行的时段"/>
        <article v-for="slot in slots" :key="slot.id">
          <div><b>{{slot.automatic ? slot.time : '手动'}} · {{slot.name}}</b>
            <p class="helper">{{slot.modules.filter(m=>m.enabled).map(m=>[definitions[m.kind]?.name||m.kind, definitions[m.kind]?.notice].filter(Boolean).join(' ')).join(' → ')||'未启用模块'}}</p>
            <small v-if="protectionHint(slot.modules,slot.timeout_seconds)">{{protectionHint(slot.modules,slot.timeout_seconds)}}</small></div>
          <NButton type="primary" secondary :loading="sending" :disabled="!slot.modules.some(m=>m.enabled && definitions[m.kind]?.available !== false)" @click="launch(slot)">立即执行</NButton>
        </article>
        <NButton text type="primary" :disabled="sending" @click="emit('plan',selected)">去配置执行计划 →</NButton>
      </template>
      <template v-else>
      <div class="actions">
        <NButton v-for="[kind,label] in shortcuts" :key="kind" size="small" secondary type="primary"
          :disabled="sending||modules.length>=50||!definitions[kind]?.available" @click="shortcut(kind)">{{label}}</NButton>
      </div>
      <label>任务保护上限（分钟）<NInputNumber :value="timeoutSeconds===undefined ? null : Math.ceil(timeoutSeconds/60)"
        :min="1" :max="420" :precision="0" clearable :placeholder="'默认 '+(week.default_timeout_minutes??defaultTimeoutMinutes)+' 分钟'" :disabled="sending"
        @update:value="setTimeoutMinutes"/></label>
      <p v-if="protection" class="helper">{{protection}}</p>
      <NEmpty v-if="!modules.length" description="选择本次要运行的模块"/>
      <ol v-else class="compose-list">
        <li v-for="(m,i) in modules" :key="m.id">
          <button class="edit-module" :disabled="sending || definitions[m.kind]?.available === false" @click="edit={item:m}">
            <ModuleIcon :kind="m.kind" />
            <b>{{definitions[m.kind]?.name || m.kind}}<ModuleExpiry :module="definitions[m.kind]"/></b><small>{{definitions[m.kind]?.notice || moduleSummary(m,definitions[m.kind])}}</small>
          </button>
          <NButton text :disabled="sending||!canMove(i,-1)" :aria-label="'上移第'+(i+1)+'项'" @click="move(i,-1)">上移</NButton>
          <NButton text :disabled="sending||!canMove(i,1)" :aria-label="'下移第'+(i+1)+'项'" @click="move(i,1)">下移</NButton>
          <NButton text :disabled="sending" :aria-label="'移除第'+(i+1)+'项'" @click="remove(i)">移除</NButton>
        </li>
      </ol>
      <NButton :disabled="sending||modules.length>=50" @click="edit={}">＋ 添加更多模块</NButton>
      <WeekModules v-if="edit" immediate :modules="modules" :timeout-seconds="configuredSeconds" :initial-kind="edit.kind" :mode="edit.item?'edit':'add'" :module="edit.item" :week="week"
        :account-name="options.find(a=>a.value===selected)?.label || ''" :catalog="catalog" :targets="targets"
        @apply="apply" @close="edit=undefined"/>
      </template>
    </template>
    <template #footer><div class="week-modal-actions"><NButton :disabled="sending" @click="emit('close')">取消</NButton>
      <NButton v-if="!today" type="primary" :loading="sending" :disabled="!runnable" @click="run">立即执行</NButton></div></template>
  </NModal>
</template>
<style scoped>
.week-modal-actions{display:flex;justify-content:flex-end;gap:10px}
.actions,article{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
article{padding:16px;background:var(--surface-muted);border-radius:10px;justify-content:space-between}
article>div{flex:1;min-width:150px;overflow-wrap:anywhere}
@media(max-width:520px){.compose-list li{flex-wrap:wrap}.compose-list .edit-module{flex-basis:80%}}

label{display:grid;gap:6px;margin-bottom:20px}.n-empty{padding:20px 0 24px}
.compose-list{padding:0;counter-reset:module}.compose-list li{display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid var(--border)}
.compose-list li:before{counter-increment:module;content:counter(module);color:#60738a;font-variant-numeric:tabular-nums}
.edit-module{flex:1;min-width:0;display:grid;grid-template-columns:auto 1fr;gap:3px 8px;text-align:left;background:none;border:0;color:inherit;cursor:pointer}
.edit-module .module-icon{grid-row:span 2;align-self:center}
.edit-module small{font-size:12px;color:var(--text-secondary)}
</style>
