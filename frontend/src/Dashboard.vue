<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NForm, NFormItem, NInput, NModal, NSelect, NSwitch, NTag, useMessage, useDialog } from 'naive-ui'
import { api, apiPath, bootstrapShare, shareId, defaults, statusLabels, timeLabel, type Account, type AuthStatus, type Run, type RunEvent, type Schedule, type Task, type QueueStats } from './api'
import ReadOnlyPreview from './ReadOnlyPreview.vue'
import LiveSession from './LiveSession.vue'
import OverviewStats from './OverviewStats.vue'
import TaskParameters from './TaskParameters.vue'
import ScheduleEditor, { type ScheduleBody } from './ScheduleEditor.vue'
import { commonTasks } from './taskOptions'
import { scheduleLabel } from './schedule'
import CloudQueue from './QueueStats.vue'
import WeekPlanner from './WeekPlanner.vue'
import RunComposer from './RunComposer.vue'
import type { WeekTarget } from './weekPlan'
import SystemPerformance from './SystemPerformance.vue'
import RunPerformance from './RunPerformance.vue'
import RunReport from './RunReport.vue'
import RunTimeline from './RunTimeline.vue'
import { diagnosticEvent, durationLabel, loadRunEvents, mergeRunEvents } from './runPresentation'
import AccountActivityPanel from './AccountActivity.vue'
import AccessSettings from './AccessSettings.vue'
import AccountShare from './AccountShare.vue'
const message = useMessage(), dialog = useDialog()
const authenticated = ref(false), booting = ref(true), token = ref(''), busy = ref(false)
const authRequired = ref(true), shareTarget=ref<Account|null>(null), bootError=ref('')
const tab = ref('overview'), accounts = ref<Account[]>([]), runs = ref<Run[]>([]), schedules = ref<Schedule[]>([]), tasks = ref<Task[]>([]), diagnostics = ref<any>(null)
const accountModal = ref(false), accountEdit = ref<string|null>(null), accountForm = ref({name:'',expected_uid:'',login_phone:'',enabled:true})
const taskModal = ref(false), developerTask = ref(false), quickDaily = ref(false), selectedAccount = ref<string|null>(null), selectedTask = ref('daily_routine'), params = ref<Record<string,any>>({})
const scheduleModal=ref(false), scheduleEdit=ref<Schedule|null>(null), scheduleAccount=ref<string|null>(null)
const planTarget = ref<WeekTarget|null>(null), weekDirty=ref(false)
const composer=ref<{accountId:string;previous?:Run}>()
const keepWeek=ref(false)
const detail = ref<Run|null>(null), logEvents = ref<RunEvent[]>([])
const queueStats = ref<QueueStats|null>(null)
let poll: ReturnType<typeof setInterval> | undefined, stream: EventSource | null = null
const recordTabs = ['执行日志','诊断日志','执行结果','性能'] as const
const recordTab = ref<typeof recordTabs[number]>('执行日志')
const currentPhase = computed(()=>{
  const latest=[...logEvents.value].reverse()
  return latest.find(e=>e.details.task_phase)?.message || latest.find(e=>!diagnosticEvent(e))?.message
})
const elapsed = computed(()=>detail.value?.started_at == null ? null :
  (detail.value.finished_at ?? Date.now()/1000)-detail.value.started_at)
let detailRequest = 0
let flushLogs:ReturnType<typeof setTimeout>|undefined
const tabs = [{id:'overview',label:'运行总览',icon:'◈'},{id:'accounts',label:'账号管理',icon:'◎'},{id:'activity',label:'执行统计',icon:'▤'},{id:'routine',label:'每周计划',icon:'☷'},{id:'schedules',label:'自动运行',icon:'◷'},{id:'queue',label:'云端排队',icon:'⋯'},{id:'runs',label:'任务与日志',icon:'≡'},{id:'system',label:'系统与设置',icon:'⚙'}].filter(t=>!shareId||t.id!=='system')
const title = computed(() => tab.value==='run_detail'?'执行详情':tabs.find(t=>t.id===tab.value)?.label)
const visibleSchedules=computed(()=>schedules.value.filter(s=>!['cloud_time','cloud_management'].includes(s.task_id)).sort((a,b)=>(a.next_run_at??Infinity)-(b.next_run_at??Infinity)))
const activeRuns=computed(()=>runs.value.filter(r=>r.status==='running'))
const active = computed(() => activeRuns.value[0])
function metricsFor(id?:string){return diagnostics.value?.workers?.find((w:any)=>w.run_id===id)?.metrics}
async function settingsSaved(){const status=await api<AuthStatus>('/auth/status');authRequired.value=status.auth_required;await refresh()}
const waiting = computed(() => runs.value.filter(r=>r.status==='queued'))
const accountOptions = computed(() => accounts.value.filter(a=>a.enabled).map(a=>({label:a.name,value:a.id})))
const taskOptions = computed(() => (developerTask.value?tasks.value.filter(t=>!commonTasks(tasks.value).includes(t)&&t.id!=='login'&&t.id!=='routine_plan'):commonTasks(tasks.value)).map(t=>({label:t.name,value:t.id})))
const task = computed(() => tasks.value.find(t=>t.id===selectedTask.value))

function name(id:string) { return accounts.value.find(a=>a.id===id)?.name || '账号' }
function taskName(id:string) { return tasks.value.find(t=>t.id===id)?.name || id }
function nextTime(schedule:Schedule) {
  return schedule.next_run_at ? new Intl.DateTimeFormat('zh-CN',{timeZone:schedule.timezone,
    dateStyle:'short',timeStyle:'short',hour12:false}).format(schedule.next_run_at*1000) : '—'
}
function statusType(status:string):'success'|'error'|'warning'|'info'|'default' { return ['succeeded','ready'].includes(status)?'success':['failed'].includes(status)?'error':['waiting_login','required','interrupted','partial'].includes(status)?'warning':['running','queued'].includes(status)?'info':'default' }
async function perform(action:()=>Promise<void>) { busy.value=true; try { await action() } catch(e) { message.error((e as Error).message) } finally { busy.value=false } }
async function refresh() {
  if (!authenticated.value) return
  const data = await Promise.all([api<Account[]>('/accounts'),api<Run[]>('/runs'),api<Schedule[]>('/schedules'),api<any>('/diagnostics'),api<QueueStats>('/queue/stats')])
  ;[accounts.value,runs.value,schedules.value,diagnostics.value,queueStats.value]=data
  if (detail.value) detail.value = runs.value.find(r=>r.id===detail.value?.id) || detail.value
}
async function signIn() { await perform(async()=>{ const status=await api<AuthStatus>('/auth/login','POST',{token:token.value});token.value='';authenticated.value=status.authenticated;authRequired.value=status.auth_required;tasks.value=await api<Task[]>('/tasks');await refresh() }) }
async function signOut() { await api('/auth/logout','POST'); expire() }
function expire() { authenticated.value=false;authRequired.value=true; detail.value=null; stream?.close() }
function editAccount(account?:Account) { accountEdit.value=account?.id||null;accountForm.value={name:account?.name||'',expected_uid:account?.expected_uid||'',login_phone:account?.login_phone||'',enabled:account?.enabled??true};accountModal.value=true }
async function saveAccount(startLogin=false) { await perform(async()=>{const saved=await api<Account>('/accounts'+(accountEdit.value?'/'+accountEdit.value:''),accountEdit.value?'PUT':'POST',{...accountForm.value,expected_uid:accountForm.value.expected_uid||null,login_phone:accountForm.value.login_phone||null});accountModal.value=false;await refresh();message.success('账号已保存');if(startLogin){const run=await api<Run>('/runs','POST',{account_id:saved.id,task_id:'login',params:{}});await openDetail(run)}else if(!accountEdit.value)openWeek({accountId:saved.id,settings:true})}) }
function openTask(account?:Account, kind='daily_routine', developer=false) {
  selectedAccount.value=account?.id||accountOptions.value[0]?.value||null
  selectedTask.value=kind;developerTask.value=developer;quickDaily.value=false
  params.value=defaults(tasks.value.find(t=>t.id===kind));taskModal.value=true
}
function changeTask(kind:string){selectedTask.value=kind;params.value=defaults(task.value)}
async function startRun(accountId:string,kind:string,runParams=defaults(tasks.value.find(t=>t.id===kind))){
  const run=await api<Run>('/runs','POST',{account_id:accountId,task_id:kind,params:runParams})
  taskModal.value=false;message.success('任务已加入队列');await refresh();await openDetail(run)
}
function openWeek(target:WeekTarget|null=null){
  planTarget.value=target
  tab.value='routine'
}
function chooseTab(id:string){
  if(id===tab.value)return
  const go=()=>{if(id==='routine' && !keepWeek.value)planTarget.value=null;keepWeek.value=false;tab.value=id}
  if(id!=='routine' && (tab.value==='routine'||keepWeek.value) && weekDirty.value)dialog.warning({title:'离开周计划',content:'放弃尚未保存的周计划修改？',positiveText:'放弃并离开',negativeText:'取消',onPositiveClick:go})
  else go()
}
function compose(accountId=accountOptions.value[0]?.value || '',previous?:Run){
  composer.value={accountId,previous}
}
async function composed(run:Run){
  composer.value=undefined
  if(tab.value==='routine' && weekDirty.value)keepWeek.value=true
  await openDetail(run)
}
function manualRun(account:Account) {
  return runs.value.find(r=>r.account_id===account.id && ['queued','running'].includes(r.status))
}
function openManual(account:Account) {
  const live=manualRun(account)
  if(live?.task_id==='manual_play')return openDetail(live)
  return perform(()=>startRun(account.id,'manual_play',{}))
}
function runDaily(account?:Account){
  const id=account?.id||(accountOptions.value.length===1?accountOptions.value[0]!.value:null)
  if(id){openWeek({accountId:id,runToday:true});return}
  if(!accountOptions.value.length){editAccount();return}
  openTask();quickDaily.value=true
}
async function submitTask(){await perform(async()=>{if(!selectedAccount.value)throw new Error('请先选择账号');if(selectedTask.value==='daily_routine'){taskModal.value=false;openWeek({accountId:selectedAccount.value,runToday:true});return}await startRun(selectedAccount.value,selectedTask.value,selectedTask.value==='cloud_management'?{}:params.value)})}
function openSchedule(schedule?:Schedule,accountId?:string){if(!schedule||schedule.task_id==='routine_plan'){openWeek(schedule?{accountId:schedule.account_id,planId:String(schedule.params?.plan_id),timingId:String(schedule.params?.timing_id),at:schedule.next_run_at??undefined}:null);return}scheduleEdit.value=schedule||null;scheduleAccount.value=accountId||null;scheduleModal.value=true}
async function saveSchedule(body:ScheduleBody,id?:string){await perform(async()=>{await api('/schedules'+(id?'/'+id:''),id?'PUT':'POST',body);scheduleModal.value=false;await refresh();message.success('自动运行计划已保存')})}
async function openDetail(run:Run) {
  tab.value='run_detail';window.location.hash='/runs/'+run.id
  stream?.close();stream=null;clearTimeout(flushLogs);flushLogs=undefined;detail.value=run;logEvents.value=[]
  recordTab.value=!['running','queued'].includes(run.status) && run.result?'执行结果':'执行日志'
  const request=++detailRequest
  const current=()=>request===detailRequest&&detail.value?.id===run.id
  try {
    const after=await loadRunEvents(
      cursor=>api<RunEvent[]>(`/runs/${run.id}/events?after=${cursor}`), current,
      events=>{logEvents.value=mergeRunEvents(logEvents.value,events)},
    )
    if(after===null||!current())return
    stream=new EventSource(apiPath(`/runs/${run.id}/stream?after=${after}`))
    const pending:RunEvent[]=[]
    stream.addEventListener('log',e=>{
      if(!current())return
      pending.push(JSON.parse((e as MessageEvent).data))
      if(flushLogs===undefined)flushLogs=setTimeout(()=>{
        flushLogs=undefined
        if(current())logEvents.value=mergeRunEvents(logEvents.value,pending.splice(0))
      },150)
    })
  } catch(e) {if(current())message.error((e as Error).message)}
}
async function runAction(run:Run,action:string){await perform(async()=>{await api('/runs/'+run.id+'/'+action,'POST');await refresh()})}
async function openQueueRun(id:string){await perform(async()=>openDetail(await api<Run>('/runs/'+id)))}
function openRoutineTask(accountId:string,kind:string){if(kind==='daily_routine'){openWeek({accountId,runToday:true});return}if(!busy.value)void perform(()=>startRun(accountId,kind))}
async function readRoute(){const path=window.location.hash.slice(1);const match=path.match(/^\/runs\/([0-9a-f]{32})$/);if(match){if(detail.value?.id!==match[1])await openDetail(await api<Run>('/runs/'+match[1]));return}const page=path.replace(/^\//,'');if(page==='cloud'){openWeek({settings:true});return}if(tabs.some(t=>t.id===page))chooseTab(page)}
function routeChanged(){void readRoute().catch(e=>message.error((e as Error).message))}
watch(tab,value=>{if(value!=='run_detail'){detail.value=null;window.location.hash='/'+value}})
watch(detail,v=>{if(!v){++detailRequest;stream?.close();stream=null}})
onMounted(async()=>{window.addEventListener('auth-expired',expire);window.addEventListener('hashchange',routeChanged);try{await bootstrapShare();const status=await api<AuthStatus>('/auth/status');authenticated.value=status.authenticated;authRequired.value=status.auth_required;if(authenticated.value){tasks.value=await api<Task[]>('/tasks');await refresh();await readRoute()}}catch(e){bootError.value=(e as Error).message;message.error(bootError.value)}finally{booting.value=false}poll=setInterval(()=>refresh().catch(()=>{}),2500)})
onBeforeUnmount(()=>{clearTimeout(flushLogs);++detailRequest;clearInterval(poll);stream?.close();window.removeEventListener('auth-expired',expire);window.removeEventListener('hashchange',routeChanged)})
</script>
<template>
  <div v-if="booting" class="boot">正在连接 Cloud NTE…</div>
  <section v-else-if="!authenticated&&shareId" class="panel" style="max-width:560px;margin:15vh auto"><h1>账号链接无法访问</h1><p class="helper">{{bootError||'请使用完整的长期链接重新进入，或向账号管理者索取新链接。'}}</p></section>
  <div v-else-if="!authenticated" class="login-page"><div class="login-art"><div class="brand"><span class="brand-mark">N</span>CLOUD NTE</div><h1>云端跑日常，<br><em>把时间留给你。</em></h1><p>用好赠送的云游戏时长，按计划处理日常与周活。<br>无需运行本地游戏客户端，减少重复操作。</p><div class="orbit"><span>◈</span></div><small>LOCAL FIRST · BROWSER AUTOMATION</small></div><div class="login-form"><span class="eyebrow">CONTROL CENTER</span><h2>欢迎回来</h2><p>输入系统设置中保存的管理口令，进入控制台。</p><NForm @submit.prevent="signIn"><NFormItem label="管理口令"><NInput v-model:value="token" type="password" show-password-on="click" placeholder="输入管理口令" @keyup.enter="signIn"/></NFormItem><NButton type="primary" block size="large" :loading="busy" @click="signIn">进入控制台 →</NButton></NForm><div class="login-note">使用系统设置中保存的管理口令。通过启动参数首次开启口令的兼容部署，可在应用数据目录的 <code>admin-token</code> 文件中读取初始口令。</div><small>运行会占用云游戏时长；部分任务和浏览器适配仍在验证。</small></div></div>
  <div v-else class="app-shell">
    <aside class="sidebar"><div class="brand"><span class="brand-mark">N</span><div>CLOUD NTE<small>云异环助手</small></div></div><div class="nav-label">工作空间</div><nav><button v-for="item in tabs" :key="item.id" :class="{selected:tab===item.id}" @click="chooseTab(item.id)"><span>{{ item.icon }}</span>{{ item.label }}<i v-if="item.id==='runs' && waiting.length">{{ waiting.length }}</i></button></nav><div class="sidebar-bottom"><div class="engine-card"><span class="dot online"/>执行引擎在线<small>并发 {{ diagnostics?.concurrency||1 }} · {{ diagnostics?.headless?'无头模式':'有头调试' }}</small></div><button v-if="authRequired" class="logout" @click="signOut">退出管理界面 ↗</button><small v-else>免口令访问</small><small>Cloud NTE / v{{ diagnostics?.version||'0.1.0' }}</small></div></aside>
    <main><header class="topbar"><div class="breadcrumb">工作空间 <span>/</span> {{ title }}</div><span class="local-badge">● {{shareId?'账号专属空间':'管理工作空间'}}</span></header><div class="page-content">
      <div class="page-heading"><div><span v-if="tab!=='routine'" class="eyebrow">{{ tab==='overview'?'YOUR DAILY COMPANION':'CLOUD NTE / CONTROL CENTER' }}</span><h1>{{ title }}</h1><p v-if="tab!=='routine'">{{ tab==='overview'?'云端跑日常，把时间留给你。':'管理你的云异环自动化工作空间。' }}</p></div><div v-if="!['routine','cloud','system'].includes(tab)" class="heading-actions"><NButton v-if="tab==='overview'" type="primary" secondary :disabled="!accountOptions.length" @click="compose()">编排并运行</NButton><NButton v-if="!['accounts','schedules'].includes(tab)" :disabled="busy" @click="openTask()">其他任务</NButton><NButton type="primary" size="large" :disabled="busy" @click="tab==='accounts'?editAccount(shareId?accounts[0]:undefined):tab==='schedules'?openSchedule():runDaily()">{{ tab==='accounts'?(shareId?'编辑账号':'＋ 添加账号'):tab==='schedules'?'＋ 添加计划':'运行日常' }}</NButton></div></div>
      <NAlert v-if="diagnostics && !diagnostics.browser_installed" type="warning" style="margin-bottom:20px">浏览器运行时尚未就绪。请按 README 安装运行时后启动账号登录。</NAlert>
      <template v-if="tab==='overview'">
        <NAlert v-if="queueStats?.current" type="info" style="margin-bottom:20px">{{ queueStats.current.node }} 官方队列：第 {{ queueStats.current.position ?? '—' }} / {{ queueStats.current.total ?? '—' }} 名，已等待 {{ Math.floor(queueStats.current.wait_seconds/60) }} 分钟。<NButton text type="primary" @click="tab='queue'">查看排队统计 →</NButton></NAlert>
        <section v-if="activeRuns.length>1" class="panel parallel-runs"><div class="section-title"><h2>正在执行 · {{activeRuns.length}} 个账号</h2></div><div v-for="run in activeRuns" :key="run.id" class="parallel-run"><div><b>{{name(run.account_id)}}</b><p>{{run.plan_name||taskName(run.task_id)}}</p></div><span>{{Math.round(metricsFor(run.id)?.tree_rss_mb||0)}} MB</span><NButton secondary type="primary" @click="openDetail(run)">查看执行</NButton></div></section>
        <OverviewStats :accounts="accounts" :runs="runs" :schedules="schedules" :tasks="tasks" @schedules="tab='schedules'"/>
        <div class="overview-grid"><section class="panel current-run"><div class="section-title"><h2>当前执行</h2><span class="subtle">LIVE STATUS</span></div><template v-if="active"><div class="run-orbit running">◈</div><h3>{{ active.plan_name||taskName(active.task_id) }}</h3><p>{{ name(active.account_id) }} · 开始于 {{ timeLabel(active.started_at) }}</p><NButton type="primary" secondary @click="openDetail(active)">查看执行与实时画面</NButton></template><template v-else><div class="run-orbit">◈</div><h3>一切就绪，等待下一次出发</h3><p>添加账号并完成登录，即可安排你的第一个任务。</p><NButton @click="runDaily()" :disabled="busy">{{ accounts.length?'立即运行日常':'添加第一个账号' }} →</NButton></template></section><section class="panel quick-start"><div class="section-title"><h2>开始使用</h2><span class="subtle">QUICK START</span></div><div class="step"><b>01</b><div><h3>添加并绑定账号</h3><p>为每个账号保留独立登录状态。</p></div></div><div class="step"><b>02</b><div><h3>完成一次登录</h3><p>在接管画面中处理验证码与短信。</p></div></div><div class="step"><b>03</b><div><h3>安排任务与计划</h3><p>按账号安排日常与周活，定时执行。</p></div></div><div class="poc-note">利用赠送的云游戏时长，无需运行本地游戏客户端。先保存任务配置，再启用计划。运行会占用云时长，部分日常、周活与浏览器适配仍在验证，请在运行详情核对结果。</div></section></div>
      </template>
      <CloudQueue v-if="tab==='queue'" :stats="queueStats" @open="openQueueRun"/>
      <AccountShare v-if="tab==='accounts'&&shareTarget&&!shareId" :account-id="shareTarget.id" :name="shareTarget.name" @close="shareTarget=null"/>
      <AccountActivityPanel v-if="tab==='activity'" :accounts="accounts" :runs="runs" @run="openRoutineTask" @open="openQueueRun"/>
      <div v-if="tab==='routine'||keepWeek" v-show="tab==='routine'">
        <WeekPlanner :accounts="accounts" :target="planTarget" @dirty="v=>weekDirty=v" @compose="compose" @open="openDetail" @saved="refresh"/>
      </div>
      <RunComposer v-if="composer" :accounts="accounts" :account-id="composer.accountId" :previous="composer.previous" @close="composer=undefined" @open="composed"/>
      <section v-if="tab==='accounts'" class="panel"><div class="section-title"><h2>我的账号 <span class="count">{{ accounts.length }}</span></h2><span class="subtle">每个账号独立保存登录态</span></div><NEmpty v-if="!accounts.length" description="还没有账号，先添加一个" style="padding:60px"/><div v-else class="account-grid"><article v-for="account in accounts" :key="account.id" class="account-card"><div class="account-top"><div class="avatar">{{ account.name.slice(0,1) }}</div><NTag :type="statusType(account.auth_status)" round size="small">{{ account.enabled?(statusLabels[account.auth_status]||account.auth_status):'已停用' }}</NTag></div><h3>{{ account.name }}</h3><p>UID {{ account.expected_uid || '首次登录后自动绑定' }}</p><div class="account-actions"><NButton size="small" type="primary" secondary :disabled="!account.enabled||busy" @click="openRoutineTask(account.id,'login')">登录 / 接管</NButton><NButton v-if="!shareId && tasks.some(t=>t.id==='manual_play')" size="small" type="primary" :disabled="busy || !account.enabled || account.auth_status!=='ready' || (!!manualRun(account) && manualRun(account)?.task_id!=='manual_play')" @click="openManual(account)">{{manualRun(account)?.task_id==='manual_play'?'回到游玩':'手动游玩'}}</NButton><NButton size="small" :disabled="!account.enabled||busy" @click="runDaily(account)">运行日常</NButton><NButton text @click="openWeek({accountId:account.id,settings:true})">初始设置</NButton><NButton text @click="editAccount(account)">编辑</NButton><NButton v-if="!shareId" text type="primary" @click="shareTarget=account">分享链接</NButton></div></article></div></section>
      <section v-if="tab==='schedules'" class="panel"><div class="section-title"><h2>运行时间表</h2></div>
        <NEmpty v-if="!visibleSchedules.length" description="在每周计划中为时段设置时间后，会显示在这里"/>
        <div v-else class="table-wrap"><table><thead><tr><th>账号 / 任务</th><th>时间规则</th><th>下次运行</th><th>状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="s in visibleSchedules" :key="s.id"><td><b>{{name(s.account_id)}}</b><small>{{s.plan_name||taskName(s.task_id)}}</small></td>
            <td>{{scheduleLabel(s.cron)}}<small>{{s.timezone}}</small></td><td>{{nextTime(s)}}</td><td>{{s.enabled?'已开启':'已停用'}}</td><td><NButton text type="primary" @click="openSchedule(s)">{{s.task_id==='routine_plan'?'查看时段':'查看规则'}}</NButton></td></tr></tbody></table></div></section>
      <section v-if="tab==='overview'||tab==='runs'" class="panel history"><div class="section-title"><h2>{{ tab==='overview'?'最近运行':'任务与日志' }}</h2><NButton v-if="tab==='overview'" text @click="tab='runs'">查看全部 →</NButton><span v-else class="subtle">最近 200 条运行记录</span></div><NEmpty v-if="!runs.length" description="任务开始后，执行记录会显示在这里" style="padding:48px"/><div v-else class="table-wrap"><table><thead><tr><th>任务名称</th><th>账号</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody><tr v-for="run in (tab==='overview'?runs.slice(0,6):runs)" :key="run.id"><td><b>{{ run.plan_name||taskName(run.task_id) }}</b><small>{{ run.source==='schedule'?'定时触发':run.source==='retry'?'手动重试':'手动触发' }}</small></td><td>{{ name(run.account_id) }}</td><td><NTag :type="statusType(run.status)" size="small" round>{{ statusLabels[run.status]||run.status }}</NTag></td><td>{{ timeLabel(run.created_at) }}</td><td><NButton text type="primary" @click="openDetail(run)">详情</NButton></td></tr></tbody></table></div></section>
      <template v-if="tab==='system'&&!shareId"><AccessSettings @saved="settingsSaved"/><section class="panel"><div class="section-title"><h2>运行环境</h2><span class="subtle">SYSTEM HEALTH</span></div><div class="diagnostic-grid"><div><span>应用版本</span><b>{{ diagnostics?.version }}</b></div><div><span>构建提交</span><b>{{ diagnostics?.build_sha }}</b></div><div><span>浏览器版本</span><b>{{ diagnostics?.runtime?.chrome_version||'未安装' }}</b></div><div><span>资源版本</span><b>{{ diagnostics?.runtime?.resource_version||'未安装' }}</b></div><div><span>CPU OCR 模型</span><b>{{ diagnostics?.ocr_installed?'已就绪':'未安装' }}</b></div><div><span>执行模式</span><b>{{ diagnostics?.headless?'无头浏览器':'有头调试' }} / 并发 {{diagnostics?.concurrency||1}}</b></div><div><span>Python</span><b>{{ diagnostics?.python }}</b></div><div><span>平台</span><b>{{ diagnostics?.platform }}</b></div></div></section><SystemPerformance :run-id="active?.id" :metrics="metricsFor(active?.id)" settings/></template>
      <section v-if="tab==='system'" class="panel" style="margin-top:20px"><details><summary>开发与诊断工具</summary><p class="helper">链路探针用于验证浏览器、视频和输入。常用日常任务已放在运行日常与日常设置中。</p><div class="heading-actions"><NButton v-for="item in tasks.filter(t=>!commonTasks(tasks).includes(t)&&t.id!=='login'&&t.id!=='routine_plan')" :key="item.id" :disabled="busy" @click="openTask(undefined,item.id,true)">{{item.name}}</NButton></div></details></section>
      <section v-if="tab==='run_detail'&&detail" class="panel run-detail-page"><NButton text type="primary" style="margin-bottom:20px" @click="tab='runs'">← 返回任务列表</NButton><div class="detail-heading"><div><h3>{{ detail.plan_name||taskName(detail.task_id) }} · {{ name(detail.account_id) }}</h3><p>{{ timeLabel(detail.created_at) }}<span v-if="elapsed!=null"> · {{durationLabel(elapsed)}}</span></p><p v-if="detail.status==='running'">{{currentPhase || '正在准备执行'}}</p></div><NTag :type="statusType(detail.status)">{{ statusLabels[detail.status] }}</NTag><NButton v-if="['queued','running'].includes(detail.status)" type="error" secondary @click="runAction(detail,'cancel')">停止任务</NButton><NButton v-else @click="runAction(detail,'retry')">重新检查并重试</NButton><NButton v-if="detail.plan_name" :disabled="!accounts.find(a=>a.id===detail?.account_id)?.enabled" @click="compose(detail.account_id,detail)">按这次配置再编排</NButton></div>
        <p v-if="!['running','queued','waiting_login'].includes(detail.status)" class="subtle">任务已结束 · 实时控制已关闭</p>
        <NAlert v-if="detail.status==='waiting_login'" type="warning">请从账号管理打开「登录 / 接管」，完成后重新运行。</NAlert>
        <div class="record-layout" :class="{live:detail.status==='running'}">
          <div v-if="detail.status==='running'"><LiveSession v-if="['login','manual_play'].includes(detail.task_id)" :key="detail.id" :run-id="detail.id" :game-mode="detail.task_id==='manual_play'" editable/>
            <ReadOnlyPreview v-else :key="detail.id" :run-id="detail.id" :control-supported="diagnostics?.control_protocol===2"/></div>
          <div :key="detail.id" class="record-pane"><div class="record-tabs" role="tablist">
            <button v-for="item in recordTabs" :key="item" role="tab" :aria-selected="recordTab===item" @click="recordTab=item">{{item}}</button></div>
            <RunTimeline v-show="recordTab==='执行日志'" :events="logEvents" :diagnostic="false" :visible="recordTab==='执行日志'"/>
            <RunTimeline v-show="recordTab==='诊断日志'" :events="logEvents" diagnostic :visible="recordTab==='诊断日志'"/>
            <template v-if="recordTab==='执行结果'"><RunReport :run-id="detail.id" :result="detail.result||{}" :events="logEvents"/><p v-if="!detail.result" class="helper">任务结束后显示结算和逐项结果。</p></template>
            <RunPerformance v-if="recordTab==='性能'" :run-id="detail.id" :result="detail.result||{}" :events="logEvents" :current="metricsFor(detail.id)"/>
          </div>
        </div></section>
      <footer>Cloud NTE · 私有工作空间<span>自动化底座 PoC / 国服官方浏览器版</span></footer>
    </div></main>
  </div>
  <NModal v-model:show="accountModal" preset="card" :title="accountEdit?'编辑账号':'添加账号'" style="width:460px;max-width:94vw"><NForm><NFormItem label="账号名称"><NInput v-model:value="accountForm.name" placeholder="例如：主账号" maxlength="80"/></NFormItem><NFormItem label="绑定 UID（可选，首次登录后自动绑定）"><NInput v-model:value="accountForm.expected_uid" placeholder="官方通行证 UID，不是手机号"/></NFormItem><NFormItem label="登录手机号（可选，自动填入官方登录框）"><NInput v-model:value="accountForm.login_phone" placeholder="11 位手机号" :maxlength="11" :input-props="{inputmode:'tel',autocomplete:'tel'}"/></NFormItem><NFormItem label="启用账号"><NSwitch v-model:value="accountForm.enabled"/></NFormItem></NForm><NButton type="primary" block :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount()">保存账号</NButton><NButton block secondary type="primary" style="margin-top:10px" :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount(true)">保存并登录</NButton></NModal>
  <NModal v-model:show="taskModal" preset="card" :title="quickDaily?'选择账号运行日常':developerTask?'开发与诊断工具':'选择要运行的任务'" style="width:540px;max-width:94vw"><NForm :disabled="busy"><NFormItem label="账号"><NSelect v-model:value="selectedAccount" :options="accountOptions" placeholder="选择账号"/></NFormItem><NFormItem v-if="!quickDaily" label="任务"><NSelect :value="selectedTask" :options="taskOptions" @update:value="changeTask"/></NFormItem><p class="helper">{{quickDaily?'选择账号后查看今天的时段和模块。':task?.description}}</p><TaskParameters v-if="!quickDaily && !['daily_routine','cloud_management'].includes(selectedTask)" v-model="params" :task="task"/><NAlert v-if="selectedTask==='browser_probe'" type="warning" style="margin-bottom:16px">探针会进入云游戏并使用时长。输入测试会移动角色，请先将角色置于安全场景。</NAlert></NForm><NButton type="primary" block style="margin-top:20px" :loading="busy" :disabled="!selectedAccount" @click="submitTask">{{selectedTask==='daily_routine'?'选择今天的时段':'立即运行'}}</NButton></NModal>
  <ScheduleEditor v-if="scheduleModal" :schedule="scheduleEdit" :account-id="scheduleAccount" :accounts="accounts" :tasks="tasks" :busy="busy" @close="scheduleModal=false" @save="saveSchedule"/>

</template>

<style scoped>.parallel-runs{margin-bottom:20px}.parallel-run{display:flex;align-items:center;gap:18px;padding:16px 0;border-bottom:1px solid #edf0f5}.parallel-run>div{flex:1}.parallel-run p{font-size:12px;color:#8a96a8;margin-top:5px}.parallel-run>span{font-size:12px;color:#6d8097}.heading-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.page-heading{gap:16px}.heading-actions summary,summary{cursor:pointer}@media(max-width:600px){.page-heading{flex-wrap:wrap}.heading-actions{gap:8px}}</style>

<style scoped>
.live-and-log{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(260px,1fr);align-items:start;gap:20px}.live-and-log :deep(.run-timeline){margin-top:0}@media(max-width:900px){.live-and-log{grid-template-columns:minmax(0,1fr)}}
</style>
