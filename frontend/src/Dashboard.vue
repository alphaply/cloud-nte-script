<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NForm, NFormItem, NInput, NModal, NSelect, NSwitch, NTag, useMessage, useDialog } from 'naive-ui'
import { api, defaults, statusLabels, timeLabel, type Account, type AuthStatus, type Run, type RunEvent, type Schedule, type Task, type QueueStats } from './api'
import LiveSession from './LiveSession.vue'
import OverviewStats from './OverviewStats.vue'
import TaskParameters from './TaskParameters.vue'
import ScheduleEditor, { type ScheduleBody } from './ScheduleEditor.vue'
import { commonTasks } from './taskOptions'
import { scheduleLabel } from './schedule'
import CloudQueue from './QueueStats.vue'
import RoutineSettings from './RoutineSettings.vue'
import RunReport from './RunReport.vue'
import RunTimeline from './RunTimeline.vue'
import { loadRunEvents, mergeRunEvents } from './runPresentation'
import AccountActivityPanel from './AccountActivity.vue'
const message = useMessage(), dialog = useDialog()
const authenticated = ref(false), booting = ref(true), token = ref(''), busy = ref(false)
const authRequired = ref(true)
const tab = ref('overview'), accounts = ref<Account[]>([]), runs = ref<Run[]>([]), schedules = ref<Schedule[]>([]), tasks = ref<Task[]>([]), diagnostics = ref<any>(null)
const accountModal = ref(false), accountEdit = ref<string|null>(null), accountForm = ref({name:'',expected_uid:'',login_phone:'',enabled:true})
const taskModal = ref(false), developerTask = ref(false), quickDaily = ref(false), selectedAccount = ref<string|null>(null), selectedTask = ref('daily_routine'), params = ref<Record<string,any>>({})
const scheduleModal=ref(false), scheduleEdit=ref<Schedule|null>(null), scheduleAccount=ref<string|null>(null)
const detail = ref<Run|null>(null), logEvents = ref<RunEvent[]>([])
const queueStats = ref<QueueStats|null>(null)
let poll: ReturnType<typeof setInterval> | undefined, stream: EventSource | null = null
let detailRequest = 0
const tabs = [{id:'overview',label:'运行总览',icon:'◈'},{id:'accounts',label:'账号管理',icon:'◎'},{id:'activity',label:'资源与周记录',icon:'▤'},{id:'routine',label:'日常设置',icon:'☷'},{id:'schedules',label:'自动运行',icon:'◷'},{id:'queue',label:'云端排队',icon:'⋯'},{id:'runs',label:'任务与日志',icon:'≡'},{id:'system',label:'系统诊断',icon:'⚙'}]
const title = computed(() => tabs.find(t=>t.id===tab.value)?.label)
const active = computed(() => runs.value.find(r=>r.status==='running'))
const waiting = computed(() => runs.value.filter(r=>r.status==='queued'))
const accountOptions = computed(() => accounts.value.filter(a=>a.enabled).map(a=>({label:a.name,value:a.id})))
const taskOptions = computed(() => (developerTask.value?tasks.value.filter(t=>!commonTasks(tasks.value).includes(t)&&t.id!=='login'):commonTasks(tasks.value)).map(t=>({label:t.name,value:t.id})))
const task = computed(() => tasks.value.find(t=>t.id===selectedTask.value))

function name(id:string) { return accounts.value.find(a=>a.id===id)?.name || '账号' }
function taskName(id:string) { return tasks.value.find(t=>t.id===id)?.name || id }
function statusType(status:string):'success'|'error'|'warning'|'info'|'default' { return ['succeeded','ready'].includes(status)?'success':['failed'].includes(status)?'error':['waiting_login','required','interrupted'].includes(status)?'warning':['running','queued'].includes(status)?'info':'default' }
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
async function saveAccount(startLogin=false) { await perform(async()=>{const saved=await api<Account>('/accounts'+(accountEdit.value?'/'+accountEdit.value:''),accountEdit.value?'PUT':'POST',{...accountForm.value,expected_uid:accountForm.value.expected_uid||null,login_phone:accountForm.value.login_phone||null});accountModal.value=false;await refresh();message.success('账号已保存');if(startLogin){const run=await api<Run>('/runs','POST',{account_id:saved.id,task_id:'login',params:{}});await openDetail(run)}}) }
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
function runDaily(account?:Account){
  const id=account?.id||(accountOptions.value.length===1?accountOptions.value[0]!.value:null)
  if(id){if(!busy.value)void perform(()=>startRun(id,'daily_routine'));return}
  if(!accountOptions.value.length){editAccount();return}
  openTask();quickDaily.value=true
}
async function submitTask(){await perform(async()=>{if(!selectedAccount.value)throw new Error('请先选择账号');await startRun(selectedAccount.value,selectedTask.value,params.value)})}
function openSchedule(schedule?:Schedule,accountId?:string){scheduleEdit.value=schedule||null;scheduleAccount.value=accountId||null;scheduleModal.value=true}
async function saveSchedule(body:ScheduleBody,id?:string){await perform(async()=>{await api('/schedules'+(id?'/'+id:''),id?'PUT':'POST',body);scheduleModal.value=false;await refresh();message.success('自动运行计划已保存')})}
async function toggleSchedule(schedule:Schedule) { await perform(async()=>{ const {account_id,task_id,params,cron,timezone}=schedule;await api('/schedules/'+schedule.id,'PUT',{account_id,task_id,params,cron,timezone,enabled:!schedule.enabled});await refresh() }) }
function removeSchedule(schedule:Schedule) { dialog.warning({title:'删除定时计划',content:'已有运行记录会保留。',positiveText:'删除',negativeText:'取消',onPositiveClick:()=>perform(async()=>{await api('/schedules/'+schedule.id,'DELETE');await refresh()})}) }
async function openDetail(run:Run) {
  stream?.close();stream=null;detail.value=run;logEvents.value=[]
  const request=++detailRequest
  const current=()=>request===detailRequest&&detail.value?.id===run.id
  try {
    const after=await loadRunEvents(
      cursor=>api<RunEvent[]>(`/runs/${run.id}/events?after=${cursor}`), current,
      events=>{logEvents.value=mergeRunEvents(logEvents.value,events)},
    )
    if(after===null||!current())return
    stream=new EventSource(`/api/v1/runs/${run.id}/stream?after=${after}`)
    stream.addEventListener('log',e=>{
      if(current())logEvents.value=mergeRunEvents(logEvents.value,[JSON.parse((e as MessageEvent).data)])
    })
  } catch(e) {if(current())message.error((e as Error).message)}
}
async function runAction(run:Run,action:string){await perform(async()=>{await api('/runs/'+run.id+'/'+action,'POST');await refresh()})}
async function openQueueRun(id:string){await perform(async()=>openDetail(await api<Run>('/runs/'+id)))}
function openRoutineTask(accountId:string,kind:string){if(!busy.value)void perform(()=>startRun(accountId,kind))}
watch(detail,v=>{if(!v){++detailRequest;stream?.close();stream=null}})
onMounted(async()=>{window.addEventListener('auth-expired',expire);try{const status=await api<AuthStatus>('/auth/status');authenticated.value=status.authenticated;authRequired.value=status.auth_required;if(authenticated.value){tasks.value=await api<Task[]>('/tasks');await refresh()}}catch(e){message.error((e as Error).message)}finally{booting.value=false}poll=setInterval(()=>refresh().catch(()=>{}),2500)})
onBeforeUnmount(()=>{++detailRequest;clearInterval(poll);stream?.close();window.removeEventListener('auth-expired',expire)})
</script>
<template>
  <div v-if="booting" class="boot">正在连接 Cloud NTE…</div>
  <div v-else-if="!authenticated" class="login-page"><div class="login-art"><div class="brand"><span class="brand-mark">N</span>CLOUD NTE</div><h1>云端跑日常，<br><em>把时间留给你。</em></h1><p>用好赠送的云游戏时长，按计划处理日常与周活。<br>无需运行本地游戏客户端，减少重复操作。</p><div class="orbit"><span>◈</span></div><small>LOCAL FIRST · BROWSER AUTOMATION</small></div><div class="login-form"><span class="eyebrow">CONTROL CENTER</span><h2>欢迎回来</h2><p>输入本机生成的管理口令，进入控制台。</p><NForm @submit.prevent="signIn"><NFormItem label="管理口令"><NInput v-model:value="token" type="password" show-password-on="click" placeholder="输入 admin-token 文件中的口令" @keyup.enter="signIn"/></NFormItem><NButton type="primary" block size="large" :loading="busy" @click="signIn">进入控制台 →</NButton></NForm><div class="login-note">口令保存在应用数据目录的 <code>admin-token</code> 文件中。Windows 默认位于 <code>%LOCALAPPDATA%\CloudNTE</code>；macOS 位于用户应用数据目录；Docker 位于持久化数据卷。</div><small>运行会占用云游戏时长；部分任务和浏览器适配仍在验证。</small></div></div>
  <div v-else class="app-shell">
    <aside class="sidebar"><div class="brand"><span class="brand-mark">N</span><div>CLOUD NTE<small>云异环助手</small></div></div><div class="nav-label">工作空间</div><nav><button v-for="item in tabs" :key="item.id" :class="{selected:tab===item.id}" @click="tab=item.id"><span>{{ item.icon }}</span>{{ item.label }}<i v-if="item.id==='runs' && waiting.length">{{ waiting.length }}</i></button></nav><div class="sidebar-bottom"><div class="engine-card"><span class="dot online"/>执行引擎在线<small>单账号串行 · {{ diagnostics?.headless?'无头模式':'有头调试' }}</small></div><button v-if="authRequired" class="logout" @click="signOut">退出管理界面 ↗</button><small v-else>免口令访问</small><small>Cloud NTE / v{{ diagnostics?.version||'0.1.0' }}</small></div></aside>
    <main><header class="topbar"><div class="breadcrumb">工作空间 <span>/</span> {{ title }}</div><span class="local-badge">● 本机工作空间</span></header><div class="page-content">
      <div class="page-heading"><div><span class="eyebrow">{{ tab==='overview'?'YOUR DAILY COMPANION':'CLOUD NTE / CONTROL CENTER' }}</span><h1>{{ title }}</h1><p>{{ tab==='overview'?'云端跑日常，把时间留给你。':'管理你的云异环自动化工作空间。' }}</p></div><div v-if="tab!=='routine'" class="heading-actions"><NButton v-if="!['accounts','schedules'].includes(tab)" :disabled="busy" @click="openTask()">其他任务</NButton><NButton type="primary" size="large" :disabled="busy" @click="tab==='accounts'?editAccount():tab==='schedules'?openSchedule():runDaily()">{{ tab==='accounts'?'＋ 添加账号':tab==='schedules'?'＋ 添加计划':'运行日常' }}</NButton></div></div>
      <NAlert v-if="diagnostics && !diagnostics.browser_installed" type="warning" style="margin-bottom:20px">浏览器运行时尚未就绪。请按 README 安装运行时后启动账号登录。</NAlert>
      <template v-if="tab==='overview'">
        <NAlert v-if="queueStats?.current" type="info" style="margin-bottom:20px">{{ queueStats.current.node }} 官方队列：第 {{ queueStats.current.position ?? '—' }} / {{ queueStats.current.total ?? '—' }} 名，已等待 {{ Math.floor(queueStats.current.wait_seconds/60) }} 分钟。<NButton text type="primary" @click="tab='queue'">查看排队统计 →</NButton></NAlert>
        <OverviewStats :accounts="accounts" :runs="runs" :schedules="schedules" :tasks="tasks" @schedules="tab='schedules'"/>
        <div class="overview-grid"><section class="panel current-run"><div class="section-title"><h2>当前执行</h2><span class="subtle">LIVE STATUS</span></div><template v-if="active"><div class="run-orbit running">◈</div><h3>{{ taskName(active.task_id) }}</h3><p>{{ name(active.account_id) }} · 开始于 {{ timeLabel(active.started_at) }}</p><NButton type="primary" secondary @click="openDetail(active)">查看执行与实时画面</NButton></template><template v-else><div class="run-orbit">◈</div><h3>一切就绪，等待下一次出发</h3><p>添加账号并完成登录，即可安排你的第一个任务。</p><NButton @click="runDaily()" :disabled="busy">{{ accounts.length?'立即运行日常':'添加第一个账号' }} →</NButton></template></section><section class="panel quick-start"><div class="section-title"><h2>开始使用</h2><span class="subtle">QUICK START</span></div><div class="step"><b>01</b><div><h3>添加并绑定账号</h3><p>为每个账号保留独立登录状态。</p></div></div><div class="step"><b>02</b><div><h3>完成一次登录</h3><p>在接管画面中处理验证码与短信。</p></div></div><div class="step"><b>03</b><div><h3>安排任务与计划</h3><p>按账号安排日常与周活，定时执行。</p></div></div><div class="poc-note">利用赠送的云游戏时长，无需运行本地游戏客户端。先保存任务配置，再启用计划。运行会占用云时长，部分日常、周活与浏览器适配仍在验证，请在运行详情核对结果。</div></section></div>
      </template>
      <CloudQueue v-if="tab==='queue'" :stats="queueStats" @open="openQueueRun"/>
      <AccountActivityPanel v-if="tab==='activity'" :accounts="accounts" :runs="runs" @run="openRoutineTask" @open="openQueueRun"/>
      <RoutineSettings v-if="tab==='routine'" :accounts="accounts" :tasks="tasks" :running="busy" @run="openRoutineTask" @schedule="id=>openSchedule(undefined,id)"/>
      <section v-if="tab==='accounts'" class="panel"><div class="section-title"><h2>我的账号 <span class="count">{{ accounts.length }}</span></h2><span class="subtle">每个账号独立保存登录态</span></div><NEmpty v-if="!accounts.length" description="还没有账号，先添加一个" style="padding:60px"/><div v-else class="account-grid"><article v-for="account in accounts" :key="account.id" class="account-card"><div class="account-top"><div class="avatar">{{ account.name.slice(0,1) }}</div><NTag :type="statusType(account.auth_status)" round size="small">{{ account.enabled?(statusLabels[account.auth_status]||account.auth_status):'已停用' }}</NTag></div><h3>{{ account.name }}</h3><p>UID {{ account.expected_uid || '首次登录后自动绑定' }}</p><div class="account-actions"><NButton size="small" type="primary" secondary :disabled="!account.enabled||busy" @click="openRoutineTask(account.id,'login')">登录 / 接管</NButton><NButton size="small" :disabled="!account.enabled||busy" @click="runDaily(account)">运行日常</NButton><NButton text @click="editAccount(account)">编辑</NButton></div></article></div></section>
      <section v-if="tab==='schedules'" class="panel"><div class="section-title"><h2>自动运行</h2><span class="subtle">新建默认停用 · 错过的触发合并执行</span></div><NEmpty v-if="!schedules.length" description="没有计划，添加后可自动定时运行" style="padding:60px"/><div v-else class="table-wrap"><table><thead><tr><th>账号 / 任务</th><th>时间规则</th><th>下次运行</th><th>状态</th><th>操作</th></tr></thead><tbody><tr v-for="schedule in schedules" :key="schedule.id"><td><b>{{ name(schedule.account_id) }}</b><small>{{ taskName(schedule.task_id) }}</small></td><td>{{ scheduleLabel(schedule.cron) }}<small>{{ schedule.timezone }}</small></td><td>{{ timeLabel(schedule.next_run_at) }}</td><td><NSwitch :value="schedule.enabled" :disabled="busy" @update:value="toggleSchedule(schedule)"/></td><td><NButton text type="primary" :disabled="busy" style="margin-right:16px" @click="openSchedule(schedule)">编辑</NButton><NButton text type="error" :disabled="busy" @click="removeSchedule(schedule)">删除</NButton></td></tr></tbody></table></div></section>
      <section v-if="tab==='overview'||tab==='runs'" class="panel history"><div class="section-title"><h2>{{ tab==='overview'?'最近运行':'任务与日志' }}</h2><NButton v-if="tab==='overview'" text @click="tab='runs'">查看全部 →</NButton><span v-else class="subtle">最近 200 条运行记录</span></div><NEmpty v-if="!runs.length" description="任务开始后，执行记录会显示在这里" style="padding:48px"/><div v-else class="table-wrap"><table><thead><tr><th>任务名称</th><th>账号</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody><tr v-for="run in (tab==='overview'?runs.slice(0,6):runs)" :key="run.id"><td><b>{{ taskName(run.task_id) }}</b><small>{{ run.source==='schedule'?'定时触发':run.source==='retry'?'手动重试':'手动触发' }}</small></td><td>{{ name(run.account_id) }}</td><td><NTag :type="statusType(run.status)" size="small" round>{{ statusLabels[run.status]||run.status }}</NTag></td><td>{{ timeLabel(run.created_at) }}</td><td><NButton text type="primary" @click="openDetail(run)">详情</NButton></td></tr></tbody></table></div></section>
      <template v-if="tab==='system'"><section class="panel"><div class="section-title"><h2>运行环境</h2><span class="subtle">SYSTEM HEALTH</span></div><div class="diagnostic-grid"><div><span>应用版本</span><b>{{ diagnostics?.version }}</b></div><div><span>构建提交</span><b>{{ diagnostics?.build_sha }}</b></div><div><span>浏览器版本</span><b>{{ diagnostics?.runtime?.chrome_version||'未安装' }}</b></div><div><span>资源版本</span><b>{{ diagnostics?.runtime?.resource_version||'未安装' }}</b></div><div><span>CPU OCR 模型</span><b>{{ diagnostics?.ocr_installed?'已就绪':'未安装' }}</b></div><div><span>执行模式</span><b>{{ diagnostics?.headless?'无头浏览器':'有头调试' }} / 并发 1</b></div><div><span>Python</span><b>{{ diagnostics?.python }}</b></div><div><span>平台</span><b>{{ diagnostics?.platform }}</b></div></div></section><section class="panel" style="margin-top:20px"><div class="section-title"><h2>当前运行状态</h2></div><p>{{active?(diagnostics?.metrics?.task_phase?.message||"正在执行任务"):"暂无运行中的任务"}}</p><details><summary>查看底层诊断数据</summary><pre class="json-view">{{ JSON.stringify(diagnostics?.metrics||{},null,2) }}</pre></details><p class="helper">CPU、内存与画面指标来自当前 Worker；没有任务时不保持浏览器运行。</p></section></template>
      <section v-if="tab==='system'" class="panel" style="margin-top:20px"><details><summary>开发与诊断工具</summary><p class="helper">链路探针用于验证浏览器、视频和输入。常用日常任务已放在运行日常与日常设置中。</p><div class="heading-actions"><NButton v-for="item in tasks.filter(t=>!commonTasks(tasks).includes(t)&&t.id!=='login')" :key="item.id" :disabled="busy" @click="openTask(undefined,item.id,true)">{{item.name}}</NButton></div></details></section>
      <footer>Cloud NTE · 私有工作空间<span>自动化底座 PoC / 国服官方浏览器版</span></footer>
    </div></main>
  </div>
  <NModal v-model:show="accountModal" preset="card" :title="accountEdit?'编辑账号':'添加账号'" style="width:460px;max-width:94vw"><NForm><NFormItem label="账号名称"><NInput v-model:value="accountForm.name" placeholder="例如：主账号" maxlength="80"/></NFormItem><NFormItem label="绑定 UID（可选，首次登录后自动绑定）"><NInput v-model:value="accountForm.expected_uid" placeholder="官方通行证 UID，不是手机号"/></NFormItem><NFormItem label="登录手机号（可选，自动填入官方登录框）"><NInput v-model:value="accountForm.login_phone" placeholder="11 位手机号" :maxlength="11" :input-props="{inputmode:'tel',autocomplete:'tel'}"/></NFormItem><NFormItem label="启用账号"><NSwitch v-model:value="accountForm.enabled"/></NFormItem></NForm><NButton type="primary" block :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount()">保存账号</NButton><NButton block secondary type="primary" style="margin-top:10px" :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount(true)">保存并登录</NButton></NModal>
  <NModal v-model:show="taskModal" preset="card" :title="quickDaily?'选择账号运行日常':developerTask?'开发与诊断工具':'选择要运行的任务'" style="width:540px;max-width:94vw"><NForm :disabled="busy"><NFormItem label="账号"><NSelect v-model:value="selectedAccount" :options="accountOptions" placeholder="选择账号"/></NFormItem><NFormItem v-if="!quickDaily" label="任务"><NSelect :value="selectedTask" :options="taskOptions" @update:value="changeTask"/></NFormItem><p class="helper">{{quickDaily?'按该账号已保存的日常步骤依次执行。':task?.description}}</p><TaskParameters v-if="!quickDaily" v-model="params" :task="task"/><NAlert v-if="selectedTask==='browser_probe'" type="warning" style="margin-bottom:16px">探针会进入云游戏并使用时长。输入测试会移动角色，请先将角色置于安全场景。</NAlert></NForm><NButton type="primary" block style="margin-top:20px" :loading="busy" :disabled="!selectedAccount" @click="submitTask">立即运行</NButton></NModal>
  <ScheduleEditor v-if="scheduleModal" :schedule="scheduleEdit" :account-id="scheduleAccount" :accounts="accounts" :tasks="tasks" :busy="busy" @close="scheduleModal=false" @save="saveSchedule"/>
  <NModal :show="!!detail" @update:show="value=>{if(!value)detail=null}" preset="card" title="运行详情" style="width:1100px;max-width:96vw"><template v-if="detail"><div class="detail-heading"><div><h3>{{ taskName(detail.task_id) }} · {{ name(detail.account_id) }}</h3><p>{{ timeLabel(detail.created_at) }}</p></div><NTag :type="statusType(detail.status)">{{ statusLabels[detail.status] }}</NTag><NButton v-if="['queued','running'].includes(detail.status)" type="error" secondary @click="runAction(detail,'cancel')">停止任务</NButton><NButton v-else @click="runAction(detail,'retry')">重新检查并重试</NButton></div><LiveSession v-if="detail.status==='running'" :run-id="detail.id" :editable="detail.task_id==='login'"/><NAlert v-if="detail.status==='waiting_login'" type="warning" style="margin:12px 0">请在账号管理中启动「登录 / 接管」，完成后重新运行此任务。</NAlert><RunTimeline :run="detail" :events="logEvents"/><RunReport :run-id="detail.id" :result="detail.result||{}" :events="logEvents"/></template></NModal>
</template>

<style scoped>.heading-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.page-heading{gap:16px}.heading-actions summary,summary{cursor:pointer}@media(max-width:600px){.page-heading{flex-wrap:wrap}.heading-actions{gap:8px}}</style>
