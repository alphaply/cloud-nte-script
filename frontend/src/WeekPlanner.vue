<script setup lang="ts">
import { protectionHint } from './protection'
import ModuleExpiry from './ModuleExpiry.vue'
import { watchModuleExpiry } from './moduleExpiry'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NCheckbox, NCheckboxGroup, NEmpty, NInput, NModal, NSelect, useDialog, useMessage } from 'naive-ui'
import { api, type Account, type Run } from './api'
import { cloneData, type ModuleCatalog } from './plans'
import { dayLabels } from './schedule'
import { compareWeekSlots, copyDay, createSlot, createUniformWeekSlots, createDefaultDailyWeek, moduleSummary, planForPreview, slotsForDays, weekdayIn, weekBody, type WeekArchive, type WeekPlan, type WeekSlot, type WeekTarget } from './weekPlan'
import WeekModules from './WeekModules.vue'
import SlotModuleList from './SlotModuleList.vue'
import ModuleIcon from './ModuleIcon.vue'
import WeekSlotEditor from './WeekSlotEditor.vue'
import PlanEditor from './PlanEditor.vue'
import StaminaBalance from './StaminaBalance.vue'
import PresetPicker from './PresetPicker.vue'

const WeekModulePlanner = defineAsyncComponent(() => import('./WeekModulePlanner.vue'))
const WeekBulkRemove = defineAsyncComponent(() => import('./WeekBulkRemove.vue'))
const props=defineProps<{accounts:Account[];target?:WeekTarget|null}>()
const emit=defineEmits<{open:[run:Run];compose:[accountId:string];saved:[];dirty:[value:boolean]}>()
const message=useMessage(), dialog=useDialog()
const accountId=ref(''), day=ref(1), week=ref<WeekPlan>(), catalog=ref<ModuleCatalog>(), targets=ref<any>()
watchModuleExpiry(catalog)
const saveError=ref('')
const batchOpen=ref(false), presetOpen=ref(false)
const removeOpen=ref(false), lastRemoval=ref<{before:string; after:string}>()
const extras=ref<string[]>([])
const original=ref(''), busy=ref(false), error=ref(''), focusId=ref('')
const slotEditor=ref<WeekSlot>(), panel=ref<{mode:'account';initialKind?:string}>()
const copyTargets=ref<number[]|null>(null), moreOpen=ref(false), legacyId=ref('')
const runId=ref(''), runOpen=ref(false), preview=ref(''), previewBusy=ref(false)
const archiveId=ref<string|null>(null), archiveManagerOpen=ref(false), archiveName=ref(''), archiveBusy=ref(false)
const archives=computed<WeekArchive[]>(()=>week.value?.archives || [])
const account=computed(()=>props.accounts.find(a=>a.id===accountId.value))
const accountName=computed(()=>account.value?.name || '')
const activeAccount=computed(()=>account.value?.enabled)
const draft=computed(()=>week.value ? JSON.stringify(weekBody(week.value)) : '')
const dirty=computed(()=>!!week.value && draft.value!==original.value)
const canUndoRemoval=computed(()=>lastRemoval.value?.after === draft.value)
const slots=computed(()=>(week.value?.slots || []).filter(s=>s.weekday===day.value).sort(compareWeekSlots))
const runSlot=computed(()=>week.value?.slots.find(s=>s.id===runId.value))
const protection = computed(() => runSlot.value && protectionHint(runSlot.value.modules, runSlot.value.timeout_seconds))
const defs=computed(()=>Object.fromEntries((catalog.value?.modules||[]).map(m=>[m.kind,m])))
const runnable=(s:WeekSlot)=>s.enabled && s.modules.some(m=>m.enabled && defs.value[m.kind]?.available !== false)
const daySummary=computed(()=>dayLabels.map((_,i)=>{
  const active=(week.value?.slots || []).filter(s=>s.weekday===i+1 && runnable(s))
  const timed=active.filter(s=>s.automatic).length
  return {count:active.length,timed}
}))
let request=0
watch(dirty,v=>emit('dirty',v))
function guard(event:BeforeUnloadEvent){if(dirty.value)event.preventDefault()}
onMounted(()=>window.addEventListener('beforeunload',guard))
onBeforeUnmount(()=>{request++;window.removeEventListener('beforeunload',guard);emit('dirty',false)})
function accept(value:WeekPlan){
  saveError.value=''
  lastRemoval.value=undefined
  week.value=value
  original.value=JSON.stringify(weekBody(value))
  if(archiveId.value && !(value.archives||[]).some(a=>a.id===archiveId.value)) archiveId.value=null
  if(!archiveId.value && value.archives?.length) archiveId.value=value.archives[0]!.id
}
async function openRun(slot?:WeekSlot) {
  runId.value=slot?.id || slots.value.find(runnable)?.id || ''
  preview.value='';runOpen.value=true
  const id=accountId.value
  try {
    const status=await api<{timezone:string;checked_today:boolean}>('/accounts/'+id+'/cloud-management')
    if(accountId.value===id && week.value)week.value.cloud_checked_today=status.timezone===week.value.timezone && status.checked_today
  } catch { if(accountId.value===id && week.value)week.value.cloud_checked_today=false }
}
async function navigate(target?:WeekTarget|null) {
  if(!week.value)return
  day.value=weekdayIn(week.value.timezone,target?.at?new Date(target.at*1000):undefined)
  focusId.value=''
  if(target?.planId){
    const matches=week.value.slots.filter(s=>{
      const ref=week.value!.sources[s.id]
      return ref?.plan_id===target.planId && (!target.timingId || ref.timing_id===target.timingId)
    })
    const slot=matches.find(s=>s.weekday===day.value)||matches[0]
    if(slot){
      day.value=slot.weekday
      focusId.value=slot.id
      slotEditor.value=slot
      await nextTick()
      document.querySelector('.slot-form')?.scrollIntoView({block:'nearest'})
    }
    else {legacyId.value=target.planId;moreOpen.value=true}
  }
  if(target?.settings)panel.value={mode:'account',initialKind:'cloud_check'}
  if(target?.runToday)openRun()
}
async function load(id:string,target?:WeekTarget|null){
  if(!id)return
  const token=++request
  accountId.value=id;week.value=undefined;original.value='';error.value='';busy.value=true
  panel.value=undefined;moreOpen.value=false;legacyId.value='';runOpen.value=false;slotEditor.value=undefined;copyTargets.value=null
  batchOpen.value=false;presetOpen.value=false;removeOpen.value=false;lastRemoval.value=undefined
  try{
    const [data,modules,choices]=await Promise.all([api<WeekPlan>('/accounts/'+id+'/week-plan'),
      catalog.value||api<ModuleCatalog>('/modules'),targets.value||api('/routine/catalog')])
    if(token!==request)return
    accept(data);catalog.value=modules;targets.value={...choices as object,accountId:id};await navigate(target)
  }catch(e){if(token===request)error.value=(e as Error).message}
  finally{if(token===request)busy.value=false}
}
watch([()=>props.target,()=>props.accounts[0]?.id],([target,first])=>{
  const id=target?.accountId || accountId.value || first
  if(id && id!==accountId.value)void load(id,target)
  else if(week.value)void navigate(target)
},{immediate:true})
function switchAccount(id:string) {
  if(dirty.value)dialog.warning({title:'切换账号',content:'放弃此账号尚未保存的周计划修改？',positiveText:'放弃并切换',negativeText:'取消',onPositiveClick:()=>load(id)})
  else void load(id)
}
async function save(){
  if(!week.value)return false
  busy.value=true;saveError.value=''
  try{accept(await api<WeekPlan>('/accounts/'+accountId.value+'/week-plan','PUT',weekBody(week.value)));emit('saved');message.success('周计划已保存');return true}
  catch(e){saveError.value=(e as Error).message;return false}
  finally{busy.value=false}
}
function showMore(){
  const open=()=>{legacyId.value=week.value!.more[0]?.id||'';moreOpen.value=true}
  if(dirty.value)dialog.info({title:'打开其他清单',content:'先保存当前周计划，再编辑手动清单与高级规则。',negativeText:'取消',
    positiveText:'保存并打开',onPositiveClick:async()=>{if(await save())open()}})
  else open()
}
async function legacySaved(){
  try{accept(await api<WeekPlan>('/accounts/'+accountId.value+'/week-plan'));emit('saved')}
  catch(e){message.error((e as Error).message)}
}
function setSlot(slot:WeekSlot, days:number[]){
  const list=week.value!.slots, index=list.findIndex(s=>s.id===slot.id)
  if(index>=0)list.splice(index,1,slot)
  else list.push(...slotsForDays(slot,days))
  slotEditor.value=undefined
}
function saveCommon(kind:string,params:Record<string,any>){
  week.value!.module_defaults[kind]=cloneData(params)
  message.success('已应用到账号常用配置，保存周计划后生效')
}
function slotAction(slot:WeekSlot,key:string){
  if(key==='edit')slotEditor.value=slot
  if(key==='enable')slot.enabled=true
  if(key==='remove')dialog.warning({title:'移除时段',content:'移除「'+slot.name+'」及其中的模块？',negativeText:'取消',positiveText:'移除',
    onPositiveClick:()=>{week.value!.slots=week.value!.slots.filter(s=>s.id!==slot.id)}})
}
function pickCopyPreset(kind:'all'|'workdays'|'weekend'|'clear'){
  if(kind==='clear'){copyTargets.value=[];return}
  const pool=kind==='all'?[1,2,3,4,5,6,7]:kind==='workdays'?[1,2,3,4,5]:[6,7]
  copyTargets.value=pool.filter(d=>d!==day.value)
}
function applyDailyWeek(){
  if (!week.value) return
  week.value.slots = createDefaultDailyWeek(week.value,extras.value)
  presetOpen.value=false
  message.success('已生成七天手动时段，请核对模块和关卡后保存')
}
function applyPreset(added: WeekSlot[], replace: boolean) {
  if (!week.value || !added.length || busy.value || slotEditor.value) return
  if (replace) week.value.slots = added
  else week.value.slots.push(...added)
  day.value = added[0].weekday
  focusId.value = added[0].id
  message.success((replace ? '已替换为 ' : '已追加 ') + added.length + ' 个手动时段，核对草稿后请保存周计划')
}
function applyBatch(slots:WeekSlot[]){
  week.value!.slots=slots
  batchOpen.value=false
  message.success('已应用到草稿，保存周计划后生效')
}
function applyRemoval(slots: WeekSlot[]) {
  if (!week.value || busy.value || slotEditor.value) return
  const before = draft.value
  week.value.slots = slots
  lastRemoval.value = { before, after: draft.value }
  removeOpen.value = false
  message.success('已从草稿删除，可撤销本次操作')
}
function undoRemoval() {
  if (!week.value || !lastRemoval.value || !canUndoRemoval.value || busy.value || slotEditor.value) return
  week.value.slots = JSON.parse(lastRemoval.value.before).slots
  lastRemoval.value = undefined
}
function fillUniformWeek(){
  if(!week.value)return
  const apply=()=>{week.value!.slots=createUniformWeekSlots(week.value!);message.success('已生成每天相同的基础日常配置，可逐天按需微调后保存')}
  if(week.value.slots.length) dialog.warning({title:'生成全周通用日常',content:'将用统一日常时段覆盖当前 7 天配置（可再逐天调整），是否继续？',negativeText:'取消',positiveText:'确认生成',onPositiveClick:apply})
  else apply()
}
function openArchiveManager(){
  archiveName.value=''
  archiveManagerOpen.value=true
}
async function submitArchive(overwriteId?:string){
  if(!week.value||archiveBusy.value)return
  const currentArchive=overwriteId ? archives.value.find(a=>a.id===overwriteId) : undefined
  const label=(currentArchive?.name || archiveName.value).trim()
  if(!label){message.warning('请输入存档名称');return}
  archiveBusy.value=true
  try{
    const list=await api<WeekArchive[]>(`/accounts/${accountId.value}/week-plan/archives`,'POST',{
      ...(overwriteId?{archive_id:overwriteId}:{}),
      name:label,
      timezone:week.value.timezone,
      module_defaults:week.value.module_defaults,
      slots:week.value.slots,
    })
    week.value.archives=list
    if(!overwriteId && list[0]) archiveId.value=list[0].id
    if(!overwriteId) archiveName.value=''
    message.success(overwriteId?`已更新存档「${label}」`:`已保存整周存档「${label}」`)
  }catch(e){message.error((e as Error).message)}
  finally{archiveBusy.value=false}
}
async function applySelectedArchive(){
  if(!archiveId.value||archiveBusy.value)return
  const target=archives.value.find(a=>a.id===archiveId.value)
  if(!target)return
  const run=async()=>{
    archiveBusy.value=true
    try{
      const updated=await api<WeekPlan>(`/accounts/${accountId.value}/week-plan/archives/${target.id}/apply`,'POST')
      accept(updated);archiveManagerOpen.value=false;emit('saved');message.success(`已切换并应用整周存档「${target.name}」`)
    }catch(e){message.error((e as Error).message)}
    finally{archiveBusy.value=false}
  }
  if(dirty.value || week.value?.slots.length) dialog.warning({title:'切换整周存档',content:`应用存档「${target.name}」将替换当前 7 天周计划并更新定时规则，是否继续？`,negativeText:'取消',positiveText:'确认应用',onPositiveClick:run})
  else await run()
}
async function deleteSelectedArchive(){
  if(!archiveId.value||archiveBusy.value)return
  const target=archives.value.find(a=>a.id===archiveId.value)
  if(!target)return
  dialog.warning({title:'删除整周存档',content:`删除存档「${target.name}」？不影响当前正在使用的周计划。`,negativeText:'取消',positiveText:'删除',onPositiveClick:async()=>{
    archiveBusy.value=true
    try{
      const list=await api<WeekArchive[]>(`/accounts/${accountId.value}/week-plan/archives/${target.id}`,'DELETE')
      if(week.value) week.value.archives=list
      archiveId.value=list[0]?.id ?? null
      message.success('已删除存档')
    }catch(e){message.error((e as Error).message)}
    finally{archiveBusy.value=false}
  }})
}
function confirmCopy(){
  const to=copyTargets.value || []
  if(!to.length)return
  const apply=()=>{week.value!.slots=copyDay(week.value!.slots,day.value,to);copyTargets.value=null}
  const occupied=to.filter(d=>week.value!.slots.some(s=>s.weekday===d))
  if(occupied.length)dialog.warning({title:'替换已有安排',content:'将替换'+occupied.map(d=>dayLabels[d-1]).join('、')+'的全部时段。',negativeText:'取消',positiveText:'确认替换',onPositiveClick:apply})
  else apply()
}
async function execute(){
  const id=runId.value
  if(!id||!runSlot.value||busy.value)return
  if(dirty.value && !await save())return
  busy.value=true
  try{
    const source=week.value!.sources[id]
    const run=await api<Run>('/runs','POST',{account_id:accountId.value,task_id:'routine_plan',params:{plan_id:source.plan_id,slot_id:id,week_revision:week.value!.revision}})
    runOpen.value=false;emit('open',run)
  }catch(e){message.error((e as Error).message)}finally{busy.value=false}
}
async function estimate(){
  const s=runSlot.value
  if(!s)return
  previewBusy.value=true
  try{const value=await api<{modules:{message:string;estimated_count:number|null;planned_count?:number}[]}>('/accounts/'+accountId.value+'/plans/preview','POST',planForPreview(s,week.value!.timezone))
    if(runId.value===s.id)preview.value=value.modules.map(m=>(m.estimated_count!=null?'预计 '+m.estimated_count+'/'+m.planned_count+' 次 · ':'')+m.message).join('；')||'此时段没有待预估的体力任务'}
  catch(e){message.error((e as Error).message)}finally{previewBusy.value=false}
}
</script>

<template>
  <NEmpty v-if="!accounts.length" description="添加账号后即可安排每周计划"/>
  <div v-else class="week-workspace">
    <div class="week-account-bar"><div class="week-account"><span class="account-symbol" aria-hidden="true">◎</span>
      <NSelect v-if="accounts.length>1" :value="accountId" :options="accounts.map(a=>({value:a.id,label:a.name}))" :disabled="busy" aria-label="配置账号" @update:value="switchAccount"/>
      <strong v-else>{{accountName}}</strong><span v-if="week" class="week-zone">{{week.timezone}}</span></div>
      <div class="week-actions">
        <PresetPicker v-if="week && catalog" :key="accountId" :week="week" :catalog="catalog"
          :disabled="busy || !!slotEditor" @choose="applyPreset"/>
        <NButton size="small" type="primary" :disabled="!week||busy||!!slotEditor" @click="batchOpen=true">按模块排一周</NButton>
        <NButton size="small" :disabled="!week||busy||!!slotEditor" @click="extras=[];presetOpen=true">套用默认日常</NButton>
        <NButton size="small" :disabled="!week||busy" @click="panel={mode:'account'}">常用配置</NButton>
        <NButton size="small" :disabled="!week||busy" @click="openArchiveManager">方案存档<template v-if="archives.length"> ({{archives.length}})</template></NButton>
        <NButton size="small" type="primary" secondary :disabled="!activeAccount" @click="emit('compose',accountId)">运行任务</NButton>
      </div>
    </div>
    <p v-if="error" role="alert">{{error}} <NButton @click="load(accountId)">重新加载</NButton></p>
    <p v-else-if="!week" role="status">正在读取周计划…</p>
    <template v-else-if="catalog && targets">
      <WeekModulePlanner v-if="batchOpen" :week="week" :catalog="catalog" :targets="targets" :account-name="accountName"
                         @close="batchOpen=false" @apply="applyBatch"/>
      <WeekBulkRemove v-if="removeOpen" :key="accountId" :slots="week.slots" :catalog="catalog" :account-name="accountName"
                      @close="removeOpen=false" @apply="applyRemoval"/>
      <NModal v-model:show="presetOpen" preset="card" title="套用默认日常" class="week-modal">
        <div class="daily-template">
          <NAlert v-if="week.slots.length" type="warning">这会替换草稿中七天的全部时段。只改个别模块请使用「按模块排一周」。</NAlert>
          <b>每天 · 手动执行</b>
          <span>云游戏检查、一咖舍、物流派遣、清体力、异象家具、活跃度奖励</span>
          <small>清体力沿用账号设置。尚未配置时先检查周本，再用剩余体力刷随机界域。</small>
          <b>每周几次</b>
          <span>周三和周六收取即刻落槌收益，周六打排球周赛。</span>
          <b>可选 · 加入每天的安排</b>
          <NCheckboxGroup v-model:value="extras">
            <NCheckbox value="gifts">羁遇赠礼（优先指定角色，满级跳过）</NCheckbox>
            <NCheckbox value="bagel">呗果日常（发帖、点赞与收藏）</NCheckbox>
            <NCheckbox value="overworld_v2">锄大地 v2（警车版）</NCheckbox>
          </NCheckboxGroup>
        </div>
        <template #footer><div class="week-modal-actions"><NButton @click="presetOpen=false">取消</NButton>
          <NButton type="primary" @click="applyDailyWeek">{{ week.slots.length ? '替换七天草稿' : '套用到七天' }}</NButton></div></template>
      </NModal>
      <div class="week-strip" role="group" aria-label="选择星期">
        <button v-for="(label,i) in dayLabels" :key="label" :aria-pressed="day===i+1" :aria-label="label" @click="day=i+1;focusId=''">
          <b>{{label}}</b>
          <small v-if="daySummary[i].count">{{daySummary[i].count}}<span> 个时段 · </span>{{!daySummary[i].timed ? '手动' : daySummary[i].timed === daySummary[i].count ? '定时' : '混合'}}</small>
          <small v-else>休息</small>
        </button>
      </div>
      <div class="week-day-heading"><h2>{{dayLabels[day-1]}}<small>{{slots.length ? slots.length + ' 个时段' : '休息日'}}</small></h2><div class="week-actions">
        <NButton v-if="canUndoRemoval" size="small" text type="primary" :disabled="busy||!!slotEditor" @click="undoRemoval">撤销批量删除</NButton>
        <NButton size="small" secondary :disabled="!week.slots.length||busy||!!slotEditor" @click="removeOpen=true">批量删除时段</NButton>
        <NButton v-if="slots.length" size="small" secondary @click="copyTargets=[]">复制当天安排…</NButton>
        <NButton type="primary" size="small" @click="slotEditor=createSlot(week,day)">＋ 添加时段</NButton>
      </div></div>
      <WeekSlotEditor v-if="slotEditor" :key="slotEditor.id" :slot="slotEditor" :week="week" :creating="!week.slots.some(s=>s.id===slotEditor?.id)" :catalog="catalog" :targets="targets" :account-name="accountName" @apply="setSlot" @close="slotEditor=undefined" @common="saveCommon"/>
      <div v-if="!slots.length && !slotEditor" class="week-rest">
        <b>这天还没有安排</b>
        <p>用「按模块排一周」选择每天或每周几次，也可以单独添加时段。</p>
        <div class="week-rest-actions">
          <NButton v-if="!week.slots.length" secondary @click="fillUniformWeek">一键生成每日通用日常</NButton>
          <NButton type="primary" @click="slotEditor=createSlot(week,day)">＋ 添加时段</NButton>
        </div>
      </div>
      <article v-for="s in slots.filter(s=>s.id!==slotEditor?.id)" :id="'slot-'+s.id" :key="s.id" class="week-slot" :class="{focused:focusId===s.id}">
        <header>
          <div class="slot-time">{{s.automatic?s.time:'手动'}}<small>{{s.enabled?(s.automatic?'定时执行':'按需执行'):'已停用'}}</small></div>
          <div class="slot-title-group">
            <h3>{{s.name}}</h3>
            <span class="slot-module-count">已配 {{s.modules.filter(m=>m.enabled).length}} 个模块</span>
          </div>
          <div class="week-actions">
            <NButton v-if="!s.enabled" size="small" secondary type="primary" @click="slotAction(s,'enable')">启用</NButton>
            <NButton size="small" secondary type="primary" :disabled="!runnable(s)||!activeAccount||busy" @click="openRun(s)">立即执行</NButton>
            <NButton size="small" quaternary @click="slotAction(s,'edit')">编辑</NButton>
            <NButton size="small" quaternary type="error" @click="slotAction(s,'remove')">移除</NButton>
          </div>
        </header>
        <SlotModuleList :slot="s" :week="week" :targets="targets" :catalog="catalog" :account-name="accountName" @common="saveCommon"/>
      </article>
      <button v-if="week.more.length" class="week-more" @click="showMore">更多 · 手动清单与高级规则 ›</button>
      <p v-if="saveError" role="alert">保存失败 · {{saveError}}</p>
      <div v-if="dirty" class="week-save-bar">
        <span class="week-save-notice">未保存 · 已安排 {{ daySummary.filter(d=>d.count).length }} 天，定时 {{ daySummary.reduce((n,d)=>n+d.timed,0) }} 个时段</span>
        <NButton :disabled="busy" @click="load(accountId)">放弃修改</NButton>
        <NButton type="primary" :loading="busy" :disabled="!!slotEditor" @click="save">保存周计划</NButton>
      </div>
      <WeekModules v-if="panel" :mode="panel.mode" :initial-kind="panel.initialKind" :account-name="accountName" :week="week" :catalog="catalog" :targets="targets" @close="panel=undefined" @common="saveCommon"/>
      <NModal :show="copyTargets!==null" preset="card" class="week-modal" title="复制当天安排到其他天" @update:show="v=>{if(!v)copyTargets=null}">
        <p class="run-site-note" style="margin-top:0">将{{dayLabels[day-1]}}的全部时段、模块顺序和参数复制到所选日期（覆盖目标日原有安排）。</p>
        <div class="copy-presets">
          <NButton size="tiny" secondary type="primary" @click="pickCopyPreset('all')">全周（其余 6 天）</NButton>
          <NButton size="tiny" secondary @click="pickCopyPreset('workdays')">仅工作日</NButton>
          <NButton size="tiny" secondary @click="pickCopyPreset('weekend')">仅周末</NButton>
          <NButton size="tiny" quaternary @click="pickCopyPreset('clear')">清空</NButton>
        </div>
        <NCheckboxGroup v-if="copyTargets" v-model:value="copyTargets" class="week-check-days"><NCheckbox v-for="(label,i) in dayLabels" :key="i" :value="i+1" :disabled="day===i+1">{{label}}</NCheckbox></NCheckboxGroup>
        <template #footer><div class="week-modal-actions"><NButton @click="copyTargets=null">取消</NButton><NButton type="primary" :disabled="!copyTargets?.length" @click="confirmCopy">复制到 {{copyTargets?.length || 0}} 天</NButton></div></template>
      </NModal>
      <NModal v-model:show="runOpen" preset="card" class="week-modal" title="确认执行时段">
        <div class="run-context">{{accountName}} · {{dayLabels[day-1]}}</div>
        <NAlert :type="dirty ? 'warning' : 'info'" :show-icon="false" style="margin-bottom: 12px">
          {{ dirty ? '当前存在未保存的周计划草稿。点击下方「保存最新草稿并执行」将先保存当前全部修改，再按最新顺序与参数执行；若暂不提交草稿，请先点「取消」。' : '本次将使用当前已保存的最新周计划配置立即执行。' }}
        </NAlert>
        <NSelect v-if="slots.filter(runnable).length>1" v-model:value="runId" aria-label="选择执行时段" :options="slots.filter(runnable).map(s=>({value:s.id,label:(s.automatic?s.time:'手动')+' · '+s.name}))" @update:value="preview=''"/>
        <template v-if="runSlot"><h3 class="run-heading">{{runSlot.name}}（按以下顺序执行）</h3><ol class="week-run-list">
          <li v-for="m in runSlot.modules.filter(m=>m.enabled)" :key="m.id">
            <span class="run-module"><ModuleIcon :kind="m.kind" /><span>{{defs[m.kind]?.name || m.kind}}<ModuleExpiry :module="defs[m.kind]"/><small>{{m.kind==='cloud_check'&&week.cloud_checked_today?'今日已检查，将跳过':moduleSummary(m,defs[m.kind])}}</small></span></span>
          </li></ol>
          <p v-if="protection" class="run-site-note">{{protection}}</p>
          <p class="run-site-note">{{runSlot.modules.some(m=>m.enabled&&m.kind!=='cloud_check')?'本次将进入游戏，使用云时长。':'本次仅访问云游戏官网。'}}</p>
          <template v-if="runSlot.modules.some(m=>m.enabled&&m.kind==='stamina')">
            <StaminaBalance :reading="account?.stamina"/>
            <NButton text :loading="previewBusy" @click="estimate">预估体力</NButton>
            <p v-if="preview" class="run-site-note">{{preview}}</p>
          </template>
        </template><p v-else>当天没有可执行的时段。</p>
        <template #footer><div class="week-modal-actions"><NButton @click="runOpen=false">{{runSlot?'取消':'返回周计划'}}</NButton>
          <NButton v-if="runSlot" type="primary" :loading="busy" :disabled="!activeAccount" @click="execute">{{dirty?'保存最新草稿并执行':'确认立即执行'}}</NButton></div></template>
      </NModal>
      <NModal v-model:show="moreOpen" preset="card" class="legacy-week-modal" title="手动清单与高级规则">
        <PlanEditor v-if="moreOpen" :accounts="accounts.filter(a=>a.id===accountId)" :target="{accountId,planId:legacyId}" :allowed-ids="week.more.map(p=>p.id)" :inherited-minutes="week.default_timeout_minutes" :module-defaults="week.module_defaults" @open="r=>emit('open',r)" @saved="legacySaved"/>
      </NModal>
      <NModal v-model:show="archiveManagerOpen" preset="card" class="week-modal" title="整周方案存档">
        <div class="archive-modal-stack">
          <div class="archive-section">
            <label class="archive-label">切换或管理已有存档（{{ archives.length }} 份）</label>
            <NSelect v-model:value="archiveId" aria-label="选择整周存档" clearable filterable :disabled="archiveBusy"
              :options="archives.map(a=>({value:a.id,label:`${a.name}（${a.slots.length} 个时段）`}))"
              placeholder="暂无整周存档，可在下方另存当前周配置"/>
            <div v-if="archiveId" class="week-actions" style="margin-top:8px">
              <NButton size="small" type="primary" secondary :disabled="archiveBusy||busy" @click="applySelectedArchive">应用此存档</NButton>
              <NButton size="small" :disabled="archiveBusy||busy" @click="submitArchive(archiveId)">用当前计划覆盖</NButton>
              <NButton size="small" quaternary type="error" :disabled="archiveBusy||busy" @click="deleteSelectedArchive">删除</NButton>
            </div>
          </div>
          <div class="archive-section archive-new">
            <label class="archive-label">将当前 7 天配置另存为新存档</label>
            <div class="archive-input-row">
              <NInput v-model:value="archiveName" placeholder="例如：工作日省流 / 周末双倍清体" maxlength="80" @keyup.enter="submitArchive()"/>
              <NButton type="primary" :loading="archiveBusy" :disabled="!archiveName.trim()" @click="submitArchive()">保存</NButton>
            </div>
          </div>
        </div>
      </NModal>
    </template>
  </div>
</template>
<style>
.daily-template,.daily-template .n-checkbox-group { display:grid; gap:10px; }
.daily-template small { color:var(--muted); }
.week-account-bar .week-actions { flex-wrap:wrap; gap:8px; }
.week-workspace {
  color: var(--text);
  width: 100%;
}

.week-account-bar,
.week-account,
.week-day-heading,
.week-actions,
.week-slot > header,
.week-save-bar,
.week-modal-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.week-account-bar,
.week-day-heading {
  justify-content: space-between;
}

.week-account-bar {
  flex-wrap: wrap;
  padding: 16px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  margin-bottom: 12px;
}

.week-account {
  min-width: 0;
}

.week-account .n-select {
  width: 180px;
}

.week-zone {
  color: var(--muted);
  font-size: 12px;
}

.account-symbol {
  color: var(--accent);
  font-size: 23px;
}

.week-archives {
  margin: 0 0 16px;
  border-bottom: 1px solid var(--border);
}
.week-archives summary {
  cursor: pointer;
  padding: 8px 4px 12px;
  font-weight: 600;
}
.week-archives summary span { font-size: 12px; font-weight: 400; color: var(--muted); margin-left: 6px; }

.archive-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 14px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
}

.archive-select {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1 1 280px;
  min-width: 0;
}

.archive-select .n-select {
  max-width: 340px;
}

.week-strip {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 6px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  border-radius: 13px;
  padding: 5px;
}

.week-strip button {
  display: grid;
  justify-items: start;
  gap: 4px;
  background: transparent;
  color: var(--text-secondary);
  border: 1px solid transparent;
  border-radius: 9px;
  padding: 11px 13px;
  text-align: left;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.week-strip b {
  font-weight: 600;
  font-size: 15px;
}

.week-strip small {
  font-size: 12px;
}

.week-strip button[aria-pressed='true'] {
  background: var(--surface);
  color: var(--accent);
  border-color: var(--accent-border);
  box-shadow: var(--shadow-card);
}

.week-strip button:hover:not([aria-pressed='true']) {
  background: var(--surface-hover);
  color: var(--accent);
}

.week-more:hover {
  color: var(--accent);
}

.week-day-heading {
  margin: 26px 0 16px;
  flex-wrap: wrap;
}
.week-day-heading .week-actions { flex-wrap:wrap; }

.week-day-heading h2 {
  display: flex;
  align-items: baseline;
  gap: 10px;
  font-size: 22px;
  margin: 0;
  color: var(--text);
}

.week-day-heading h2 small {
  font-weight: 400;
  font-size: 13px;
  color: var(--muted);
}

.week-slot,
.week-rest {
  border: 1px solid var(--border);
  border-radius: 13px;
  background: var(--surface);
  margin: 0 0 16px;
  overflow: hidden;
  box-shadow: var(--shadow-card);
}

.week-slot.focused {
  border-color: var(--accent-border);
  box-shadow: 0 2px 10px var(--accent-focus-ring);
}

.week-slot > header {
  padding: 16px 20px;
  background: var(--surface-muted);
  border-bottom: 1px solid var(--border);
}

.slot-time {
  display: grid;
  gap: 2px;
  color: var(--accent);
  font-size: 20px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  border-right: 1px solid var(--border-strong);
  padding-right: 18px;
  min-width: 78px;
}

.slot-time small {
  font-weight: 400;
  font-size: 11px;
  color: var(--muted);
}

.slot-title-group {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.week-slot h3 {
  margin: 0;
  font-size: 16px;
  color: var(--text);
  overflow-wrap: anywhere;
}

.slot-module-count {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--muted);
  white-space: nowrap;
}

.week-module-list {
  list-style: none;
  padding: 0 20px;
  margin: 0;
}

.week-module-list li {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 51px;
  border-bottom: 1px solid var(--border);
}

.step-position {
  font-variant-numeric: tabular-nums;
  color: var(--muted);
  font-size: 12px;
}

.edit-module {
  align-self: stretch;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 16px;
  text-align: left;
  border: 0;
  background: transparent;
  color: var(--text);
  padding: 8px 0;
  font: inherit;
}

.edit-module b {
  min-width: 92px;
  font-size: 14px;
  font-weight: 600;
}

.edit-module > span,
.run-site-note,
.week-rest p,
.week-run-list small,
.run-context {
  font-size: 13px;
  color: var(--muted);
  line-height: 1.6;
}

.edit-module:hover b {
  color: var(--accent);
}

.week-module-list .off b {
  color: var(--muted);
}

.week-add-module,
.week-more {
  padding: 12px 20px;
  border: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  font-size: 13px;
}

.week-add-module:hover {
  background: var(--surface-hover);
}

.week-more {
  padding: 6px 0;
  color: var(--muted);
}

.week-rest {
  padding: 32px 20px;
  text-align: center;
  color: var(--text);
}

.week-rest p {
  margin: 6px 0 0;
}

.week-rest-actions {
  display: flex;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 16px;
}

.copy-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.archive-modal-stack {
  display: grid;
  gap: 18px;
}

.archive-section {
  display: grid;
  gap: 8px;
}

.archive-new {
  padding-top: 14px;
  border-top: 1px solid var(--border);
}

.archive-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.archive-input-row {
  display: flex;
  gap: 8px;
}

.week-save-bar {
  position: sticky;
  bottom: 10px;
  z-index: 4;
  margin-top: 18px;
  background: var(--savebar-bg);
  backdrop-filter: blur(10px);
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  padding: 12px 16px;
  box-shadow: var(--shadow-soft);
}

.week-save-bar > .week-save-notice {
  margin-right: auto;
  color: var(--warning-text);
  font-size: 13px;
  font-weight: 500;
}

.week-save-bar .n-button--default-type .n-button__content {
  color: var(--text-secondary);
}

.week-save-bar .n-button--primary-type,
.week-save-bar .n-button--primary-type .n-button__content {
  color: #ffffff;
}

.week-modal.n-card {
  width: min(490px, 94vw);
  max-height: 92dvh;
  overflow: auto;
}

.legacy-week-modal.n-card {
  width: min(1050px, 96vw);
  max-height: 92dvh;
  overflow: auto;
}

.week-modal-actions {
  justify-content: flex-end;
  flex-wrap: wrap;
}

.week-form {
  display: grid;
  gap: 15px;
}

.week-form > label {
  display: grid;
  gap: 6px;
}

.week-form fieldset {
  border: 0;
  padding: 0;
  margin: 0;
}

.week-form legend {
  margin-bottom: 6px;
}

.mode-options,
.week-check-days {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}

.mode-options label {
  display: flex;
  gap: 6px;
  align-items: center;
}

.week-form summary {
  cursor: pointer;
  margin: 8px 0;
}

.week-check-days {
  margin-top: 15px;
}

.run-context {
  margin-bottom: 10px;
}

.run-heading {
  font-size: 16px;
  margin: 10px 0;
  color: var(--text);
}

.week-run-list {
  padding-left: 22px;
}

.week-run-list li {
  padding: 5px 0;
}

.run-module {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  vertical-align: middle;
}

.week-run-list small {
  display: block;
}

.run-site-note {
  margin: 12px 0;
}

@media (max-width: 700px) {
  .week-strip {
    gap: 1px;
    padding: 3px;
  }

  .week-strip button {
    padding: 9px 1px;
    justify-items: center;
  }

  .week-strip small {
    font-size: 11px;
  }

  .week-account .n-select {
    width: 130px;
  }

  .week-zone {
    display: none;
  }

  .week-day-heading {
    margin-top: 20px;
    flex-wrap: wrap;
  }

  .week-actions {
    gap: 5px;
  }

  .week-slot > header {
    padding: 12px;
    gap: 10px;
    flex-wrap: wrap;
  }

  .week-slot > header .week-actions {
    width: 100%;
    justify-content: flex-end;
    padding-top: 8px;
    border-top: 1px dashed var(--border);
  }

  .slot-time {
    font-size: 17px;
    min-width: 58px;
    padding-right: 10px;
  }

  .week-slot h3 {
    font-size: 15px;
  }

  .week-module-list {
    padding: 0 12px;
  }

  .week-module-list li {
    gap: 9px;
  }

  .edit-module {
    display: grid;
    align-content: center;
    gap: 1px;
  }

  .week-save-bar {
    bottom: 0;
    padding: 10px;
    gap: 6px;
  }

  .week-account-bar {
    gap: 6px;
  }

  .week-account {
    gap: 6px;
  }

  .week-run-list small {
    overflow-wrap: anywhere;
  }
}
@media (max-width: 1070px) {
  .week-strip small span { display:none; }
}
@media (max-width: 370px) {
  .week-strip small { font-size:10px; }
}
</style>
