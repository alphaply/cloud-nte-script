<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import {
  ArrowUpCircle, ArrowUpRight, CalendarCheck, CalendarDays, CalendarRange, ChartColumn, Clock3, Gamepad2, History, LayoutDashboard, ListOrdered, Settings, Trash2,
} from 'lucide-vue-next'
import { NAlert, NButton, NCheckbox, NEmpty, NForm, NFormItem, NInput, NModal, NSelect, NSwitch, NTag, useMessage, useDialog } from 'naive-ui'
import { api, readApi, bootstrapShare, shareId, defaults, statusLabels, timeLabel, type Account, type AuthStatus, type Run, type RunPage, type RunSummary, type Schedule, type Task, type QueueStats, type UpdateStatus } from './api'
import { inspectionLabels, samePlayer, type InspectionStatus } from './inspection'
import ReadOnlyPreview from './ReadOnlyPreview.vue'
import LiveSession from './LiveSession.vue'
import StaminaBalance from './StaminaBalance.vue'
import { staminaForAccount } from './staminaBalance'
import TaskParameters from './TaskParameters.vue'
import ScheduleEditor, { type ScheduleBody } from './ScheduleEditor.vue'
import { commonTasks } from './taskOptions'
import { scheduleLabel } from './schedule'
import CloudQueue from './QueueStats.vue'
import type { WeekPlan, WeekTarget } from './weekPlan'
import type { ModuleCatalog } from './plans'
import AccountBalance from './AccountBalance.vue'
import { confirmAccountDeletion } from './accountDeletion'
import { accountDraft } from './accountForm'
import NotificationSettings from './NotificationSettings.vue'
import RunPerformance from './RunPerformance.vue'
import RunReport from './RunReport.vue'
import RunFiles from './RunFiles.vue'
import RunLogBrowser from './RunLogBrowser.vue'
import RunHistoryTable from './RunHistoryTable.vue'
import { durationLabel } from './runPresentation'
import AccountActivityPanel from './AccountActivity.vue'
import AccountShare from './AccountShare.vue'
import ThemePicker from './ThemePicker.vue'
import GuideLink from './GuideLink.vue'
import NoticeBar from './NoticeBar.vue'
import { guides } from './guides'
import { panelFor, paths } from './workspaceRoutes'
import { dashboardReads, engineStatus, pollDue, type UpdatedAt } from './dashboardPolling'

const AdvancedSettings = defineAsyncComponent(() => import('./AdvancedSettings.vue'))
const RunComposer = defineAsyncComponent(() => import('./RunComposer.vue'))
const WeekModules = defineAsyncComponent(() => import('./WeekModules.vue'))
const RedeemCenter = defineAsyncComponent(() => import('./RedeemCenter.vue'))
const redeemAccountId = ref<string | null>(null)
const SystemSettingsView = defineAsyncComponent(() => import('./SystemSettingsView.vue'))
const SystemUpdateModal = defineAsyncComponent(() => import('./SystemUpdateModal.vue'))
const TaygedoPanel = defineAsyncComponent(() => import('./TaygedoPanel.vue'))
const WeekPlanner = defineAsyncComponent(() => import('./WeekPlanner.vue'))
const InspectionLauncher = defineAsyncComponent(() => import('./InspectionLauncher.vue'))
const isLauncher = typeof location !== 'undefined' && /^\/console\/?$/.test(location.pathname)
const message = useMessage(), dialog = useDialog()
const authenticated = ref(false), booting = ref(true), token = ref(''), busy = ref(false)
const authRequired = ref(true), shareTarget = ref<Account | null>(null), bootError = ref('')
const tab = ref('accounts'), accounts = ref<Account[]>([]), runs = ref<RunSummary[]>([]), schedules = ref<Schedule[]>([]), tasks = ref<Task[]>([]), diagnostics = ref<any>(null)
const redeemAccount = computed(() => accounts.value.find(a => a.id === redeemAccountId.value))
provide(staminaForAccount, id => accounts.value.find(account => account.id === id)?.stamina)
const updateStatus = ref<UpdateStatus | null>(null), updateModalOpen = ref(false)
const recent = ref<RunSummary[]>([]), lastByAccount = ref<RunSummary[]>([]), historyRevision = ref(0)
const dailyTotal = ref(0), dailyCompleted = ref(0)
const accountModal = ref(false), editing = ref<Account>(), accountForm = ref(accountDraft())
const taskModal = ref(false), selectedAccount = ref<string | null>(null), selectedTask = ref('daily_routine'), params = ref<Record<string, any>>({})
const scheduleModal = ref(false), scheduleEdit = ref<Schedule | null>(null), scheduleAccount = ref<string | null>(null)
const planTarget = ref<WeekTarget | null>(null), weekDirty = ref(false)
const defaultsEditor = ref<{ account: Account; week: WeekPlan; catalog: ModuleCatalog; kind?:string }>()
const inspection = computed<InspectionStatus | undefined>(() => diagnostics.value?.inspection)
const inspecting = computed(() => !!inspection.value?.id)
const inspected = computed(() => inspecting.value ? accounts.value.find(a => a.id === inspection.value?.account_id) : undefined)
function inConsole(account: Account) { return samePlayer(account, inspected.value) }
function stopInspection() {
  const id = inspection.value?.id
  if (!id || !window.confirm('结束当前诊断并退出该账号的云游戏会话？')) return
  void perform(async () => {
    await api('/inspection/' + id, 'DELETE')
    await refresh()
  })
}
let consoleChannel: BroadcastChannel | undefined
const navOpen = ref(false)
const accountSection=ref('基本信息')
const composer = ref<{ accountId: string; previous?: Run }>()
const routineCatalog = ref<any>(null)
const keepWeek = ref(false)
const detail = ref<Run | null>(null), logPhase = ref('')
const queueStats = ref<QueueStats | null>(null)
let poll: ReturnType<typeof setInterval> | undefined
const recordTabs = ['执行日志', '诊断日志', '执行结果', '录像与导出', '性能'] as const
const recordTab = ref<typeof recordTabs[number]>('执行日志')
const currentPhase = computed(() => metricsFor(detail.value?.id)?.task_phase?.message || logPhase.value)
const elapsed = computed(() => detail.value?.started_at == null ? null :
  (detail.value.finished_at ?? Date.now() / 1000) - detail.value.started_at)
let detailRequest = 0
let refreshRequest = 0
let refreshing = false
const refreshFailed = ref(false)
const engine = computed(() => engineStatus(diagnostics.value, refreshFailed.value))
const lastRead: UpdatedAt = {}
const navGroups = [{ name: '工作空间', items: [
  { id: 'workspace', label: '工作台', icon: LayoutDashboard },
  { id: 'plans', label: '执行计划', icon: CalendarRange },
  { id: 'records', label: '运行与统计', icon: ChartColumn },
  ...(!shareId ? [{ id: 'system', label: '系统设置', icon: Settings }] : []),
] }]
const area=computed(()=>tab.value==='run_detail'?'records':paths[tab.value]?.split('/')[0])
const title=computed(()=>tab.value==='run_detail'?'执行详情':navGroups[0].items.find(t=>t.id===area.value)?.label)
const workspaceSections = [
  { id: 'accounts', label: '游戏账号', icon: Gamepad2 },
  { id: 'taygedo', label: '塔吉多签到', icon: CalendarCheck },
]
const needsLogin = computed(() => accounts.value.filter(a => a.enabled && a.auth_status === 'required').length)
const planSections = [
  { id: 'routine', label: '每周排班', icon: CalendarDays },
  { id: 'schedules', label: '定时总览', icon: Clock3 },
]
const recordSections = [
  { id: 'runs', label: '任务记录', icon: History },
  { id: 'activity', label: '执行统计', icon: ChartColumn },
  { id: 'queue', label: '排队监测', icon: ListOrdered },
]
const sections = computed(() => {
  if (area.value === 'workspace' && !shareId) return workspaceSections
  if (area.value === 'plans') return planSections
  if (area.value === 'records' && tab.value !== 'run_detail') return recordSections
  return []
})
const visibleSchedules = computed(() => [...schedules.value].sort((a, b) => (a.next_run_at ?? Infinity) - (b.next_run_at ?? Infinity)))
const activeRuns = computed(() => runs.value.filter(r => r.status === 'running'))
const active = computed(() => activeRuns.value[0])
function metricsFor(id?: string) { return diagnostics.value?.workers?.find((w: any) => w.run_id === id)?.metrics }
async function settingsSaved() { const status = await api<AuthStatus>('/auth/status'); authRequired.value = status.auth_required; await refresh() }
const waiting = computed(() => runs.value.filter(r => r.status === 'queued'))
const accountOptions = computed(() => accounts.value.filter(a => a.enabled).map(a => ({ label: a.name, value: a.id })))
const taskOptions = computed(() => tasks.value.filter(t => !commonTasks(tasks.value).includes(t) && t.id !== 'login' && t.id !== 'routine_plan').map(t => ({ label: t.name, value: t.id })))
const task = computed(() => tasks.value.find(t => t.id === selectedTask.value))
function name(id: string) { return accounts.value.find(a => a.id === id)?.name || '账号' }
function taskName(id: string) { return tasks.value.find(t => t.id === id)?.name || id }
function nextTime(schedule: Schedule) {
  return schedule.next_run_at ? new Intl.DateTimeFormat('zh-CN', {
    timeZone: schedule.timezone, dateStyle: 'short', timeStyle: 'short', hour12: false
  }).format(schedule.next_run_at * 1000) : '—'
}
function statusType(status: string): 'success' | 'error' | 'warning' | 'info' | 'default' {
  return ['succeeded', 'ready'].includes(status) ? 'success'
    : ['failed'].includes(status) ? 'error'
      : ['waiting_login', 'required', 'interrupted', 'partial'].includes(status) ? 'warning'
        : ['running', 'queued'].includes(status) ? 'info' : 'default'
}
async function perform(action: () => Promise<void>) { busy.value = true; try { await action() } catch (e) { message.error((e as Error).message) } finally { busy.value = false } }
const activeKey = (items: RunSummary[]) => items.map(item => `${item.id}:${item.status}`).join(',')
function resumeDashboard() {
  if (!document.hidden) void refresh().catch(() => {})
}
async function refresh(polling = false) {
  if (!authenticated.value) return
  const now = performance.now()
  const live = !!(inspecting.value || runs.value.length || queueStats.value?.current || (detail.value && ['queued','running'].includes(detail.value.status)))
  if (polling && (refreshing || !pollDue(now, lastRead, live, document.hidden))) return
  const request = ++refreshRequest
  refreshing = true
  try {
    await readDashboard(request, now, polling)
    if (request === refreshRequest) refreshFailed.value = false
  } catch (error) {
    if (request === refreshRequest) refreshFailed.value = true
    throw error
  }
  finally { if (request === refreshRequest) refreshing = false }
}
async function readDashboard(request: number, now: number, polling: boolean) {
  const view = tab.value
  const today = new Date().setHours(0, 0, 0, 0) / 1000
  // A status transition invalidates the cached balance, schedule and history in this same pass.
  const activePage = await readApi<RunSummary[]>('/runs/active')
  if (request !== refreshRequest || !authenticated.value) return
  const changed = activeKey(runs.value) !== activeKey(activePage)
  const force = !polling || changed
  const live = !!(inspecting.value || activePage.length || queueStats.value?.current)
  const reads = dashboardReads(view, now, lastRead, live, force)
  if (changed) historyRevision.value++
  runs.value = activePage
  lastRead.active = now
  // Show the run transition even if a secondary request is slow or unavailable.
  const current = detail.value
  if (current && ['queued', 'running'].includes(current.status)) {
    const summary = activePage.find(run => run.id === current.id)
    if (summary) detail.value = { ...current, ...summary }
    else {
      const finished = await readApi<Run>(`/runs/${current.id}`)
      if (request !== refreshRequest || !authenticated.value) return
      if (detail.value?.id === current.id) detail.value = finished
    }
  }
  const [accountList, scheduleList, system, queue, page] = await Promise.all([
    reads.accounts ? readApi<Account[]>('/accounts') : null,
    reads.schedules ? readApi<Schedule[]>('/schedules') : null,
    reads.diagnostics ? readApi<any>('/diagnostics') : null,
    reads.queue ? readApi<QueueStats>('/queue/stats') : null,
    reads.history ? readApi<RunPage>(`/runs/history?latest_per_account=true&limit=100&today_from=${today}`) : null,
  ])
  if (request !== refreshRequest || !authenticated.value) return
  if (accountList) { accounts.value = accountList; lastRead.accounts = now }
  if (scheduleList) { schedules.value = scheduleList; lastRead.schedules = now }
  if (system) { diagnostics.value = system; lastRead.diagnostics = now }
  if (queue) queueStats.value = queue
  if (page && view === tab.value) {
    lastRead.history = now
    dailyTotal.value = page.daily_total ?? 0
    dailyCompleted.value = page.daily_completed ?? 0
    lastByAccount.value = page.items
  }
}
async function loadUpdateStatus() {
  if (shareId || isLauncher || !authenticated.value) return
  try { updateStatus.value = await api<UpdateStatus>('/system/update') }
  catch { /* non-blocking */ }
}
async function signIn() {
  await perform(async () => {
    const status = await api<AuthStatus>('/auth/login', 'POST', { token: token.value })
    token.value = ''; authenticated.value = status.authenticated; authRequired.value = status.auth_required
    if (isLauncher) return
    ;[tasks.value, routineCatalog.value] = await Promise.all([api<Task[]>('/tasks'), api('/routine/catalog')])
    await refresh()
    void loadUpdateStatus()
    await readRoute()
  })
}
async function signOut() { await api('/auth/logout', 'POST'); expire() }
function expire() { authenticated.value = false; authRequired.value = true; detail.value = null; defaultsEditor.value = undefined; accountModal.value=false; redeemAccountId.value=null; composer.value=undefined; shareTarget.value=null; navOpen.value = false; ++detailRequest }
function editAccount(account?: Account) {
  shareTarget.value = null
  accountSection.value = '基本信息'
  editing.value = account
  accountForm.value = accountDraft(account)
  accountModal.value = true
}
function clearAccountEditor() {
  if (accountModal.value) return
  editing.value = undefined
  accountForm.value = accountDraft()
  shareTarget.value = null
}
async function accountDeleted(id: string) {
  accountModal.value = false
  accounts.value = accounts.value.filter(account => account.id !== id)
  schedules.value = schedules.value.filter(schedule => schedule.account_id !== id)
  runs.value = runs.value.filter(run => run.account_id !== id)
  lastByAccount.value = lastByAccount.value.filter(run => run.account_id !== id)
  const next = accountOptions.value[0]?.value ?? null
  if (selectedAccount.value === id) selectedAccount.value = next
  if (scheduleAccount.value === id) scheduleAccount.value = next
  if (planTarget.value?.accountId === id) planTarget.value = null
  if (detail.value?.account_id === id) detail.value = null
  historyRevision.value++
  await refresh()
}
async function bindProtagonist(account: Account) {
  await perform(async () => {
    await api(`/accounts/${account.id}`, 'PUT', { name: account.name, protagonist_name: account.protagonist_suggestion })
    await refresh()
    message.success('主角昵称已绑定，下次战斗生效')
  })
}
async function saveAccount(startLogin = false) {
  const id = editing.value?.id
  await perform(async () => {
    const saved = await api<Account>('/accounts' + (id ? '/' + id : ''), id ? 'PUT' : 'POST', {
      ...accountForm.value, login_phone: accountForm.value.login_phone || null
    })
    accountModal.value = false; await refresh(); message.success('账号已保存')
    if (startLogin) { const run = await api<Run>('/runs', 'POST', { account_id: saved.id, task_id: 'login', params: {} }); await openDetail(run) }
    else if (!id) openWeek({ accountId: saved.id, settings: true })
  })
}
function openTask(kind:string) {
  selectedAccount.value = accountOptions.value[0]?.value || null
  selectedTask.value = kind
  params.value = defaults(tasks.value.find(t => t.id === kind)); taskModal.value = true
}
function changeTask(kind: string) { selectedTask.value = kind; params.value = defaults(task.value) }
async function startRun(accountId: string, kind: string, runParams = defaults(tasks.value.find(t => t.id === kind))) {
  const run = await api<Run>('/runs', 'POST', { account_id: accountId, task_id: kind, params: runParams })
  taskModal.value = false; message.success('任务已加入队列'); await openDetail(run)
}
function openWeek(target: WeekTarget | null = null) {
  planTarget.value = target
  tab.value = 'routine'
}
function chooseTab(id: string) {
  navOpen.value = false
  if (id === tab.value) return
  const go = () => { if (id === 'routine' && !keepWeek.value) planTarget.value = null; keepWeek.value = false; tab.value = id }
  if (id !== 'routine' && (tab.value === 'routine' || keepWeek.value) && weekDirty.value) {
    dialog.warning({ title: '离开每周计划', content: '放弃尚未保存的周计划修改？', positiveText: '放弃并离开', negativeText: '取消', onPositiveClick: go })
  } else go()
}
function compose(accountId = accountOptions.value[0]?.value || '', previous?: Run) {
  composer.value = { accountId, previous }
}
async function composed(run: Run) {
  composer.value = undefined
  if (tab.value === 'routine' && weekDirty.value) keepWeek.value = true
  message.success('任务已加入队列')
  await openDetail(run)
}
function activeRunFor(account: Account) {
  return runs.value.find(r => r.account_id === account.id && ['running', 'queued'].includes(r.status))
}
function refreshBalance(account: Account) {
  if (busy.value || activeRunFor(account)) return
  return perform(async () => {
    await api<Run>('/runs', 'POST', { account_id: account.id, task_id: 'cloud_balance', params: {} })
    await refresh()
    message.success('已提交账户数据更新')
  })
}
function openAccountDefaults(account: Account, kind?:string) {
  return perform(async () => {
    const [week, catalog] = await Promise.all([api<WeekPlan>('/accounts/' + account.id + '/week-plan'), api<ModuleCatalog>('/modules')])
    if(accountModal.value && editing.value?.id===account.id) defaultsEditor.value = { account, week, catalog, kind }
  })
}
async function saveAccountDefault(kind: string, params: Record<string, any>) {
  const editor = defaultsEditor.value
  if (!editor) return
  editor.week = await api<WeekPlan>('/accounts/' + editor.account.id + '/week-plan', 'PATCH', {
    revision: editor.week.revision, module: { kind, params },
  })
  if (kind === 'cloud_check' && editing.value?.id === editor.account.id) {
    accountForm.value.redeem_play_card = editor.week.module_defaults.cloud_check.cloud.redeem_play_card
    await refresh()
  }
  message.success('已保存到「' + editor.account.name + '」的模块默认值')
}
function latestFinishedFor(account: Account) {
  return lastByAccount.value.find(r => r.account_id === account.id)
}
function manualRun(account: Account) {
  return activeRunFor(account)
}
function openManual(account: Account) {
  const live = manualRun(account)
  if (live?.task_id === 'manual_play') return openDetail(live)
  return perform(() => startRun(account.id, 'manual_play', {}))
}
async function submitTask() {
  await perform(async () => {
    if (!selectedAccount.value) throw new Error('请先选择账号')
    if (selectedTask.value === 'daily_routine') { taskModal.value = false; openWeek({ accountId: selectedAccount.value, runToday: true }); return }
    await startRun(selectedAccount.value, selectedTask.value, selectedTask.value === 'cloud_management' ? {} : params.value)
  })
}
function openSchedule(schedule?: Schedule, accountId?: string) {
  if (!schedule || schedule.task_id === 'routine_plan') {
    openWeek(schedule ? { accountId: schedule.account_id, planId: String(schedule.params?.plan_id), timingId: String(schedule.params?.timing_id), at: schedule.next_run_at ?? undefined } : null)
    return
  }
  scheduleEdit.value = schedule || null; scheduleAccount.value = accountId || null; scheduleModal.value = true
}
async function saveSchedule(body: ScheduleBody, id?: string) {
  await perform(async () => { await api('/schedules' + (id ? '/' + id : ''), id ? 'PUT' : 'POST', body); scheduleModal.value = false; await refresh(); message.success('自动运行计划已保存') })
}
async function openDetail(entry: Run | RunSummary) {
  const request = ++detailRequest
  try {
    const run = 'params' in entry ? entry : await readApi<Run>(`/runs/${entry.id}`)
    if (request !== detailRequest) return
    detail.value = run
    logPhase.value = ''
    recordTab.value = run.result || run.result_expired ? '执行结果' : '执行日志'
    tab.value = 'run_detail'
    window.location.hash = '/runs/' + run.id
  } catch (e) { if (request === detailRequest) message.error((e as Error).message) }
}
async function runAction(run: RunSummary, action: string) {
  await perform(async () => {
    const next = await api<Run | { ok?: boolean }>('/runs/' + run.id + '/' + action, 'POST')
    await refresh()
    if (action === 'retry' && next && 'id' in next) {
      message.success(next.status === 'queued' ? '已重新加入队列，正在打开新任务' : '已重新启动任务')
      await openDetail(next)
    } else if (action === 'cancel') {
      message.success(run.status === 'queued' ? '已取消排队任务' : '已发送停止任务请求')
    }
  })
}
async function deleteQueuedRun(run: RunSummary) {
  await perform(async () => {
    await api('/runs/' + run.id, 'DELETE')
    if (detail.value?.id === run.id) {
      detail.value = null
      tab.value = 'runs'
    }
    await refresh()
    message.success('已删除排队任务')
  })
}
async function openQueueRun(id: string) { await perform(async () => openDetail(await api<Run>('/runs/' + id))) }
function openRoutineTask(accountId: string, kind: string) {
  if (kind === 'daily_routine') { compose(accountId); return }
  if (!busy.value) void perform(() => startRun(accountId, kind))
}
async function readRoute() {
  const path = window.location.hash.slice(1)
  const match = path.match(/^\/runs\/([0-9a-f]{32})$/)
  if (match) { if (detail.value?.id !== match[1]) await openDetail(await readApi<Run>('/runs/' + match[1])); return }
  const page = path.replace(/^\//, '')
  if(page==='system/strategy' && !shareId){chooseTab('system');return}
  if (page === 'cloud') { openWeek({ settings: true }); return }
  const target=panelFor(page,!!shareId)
  if(target){
    if(paths[target]!==page)history.replaceState(null,'','#/'+paths[target])
    chooseTab(target)
  }
}
function routeChanged() { void readRoute().catch(e => message.error((e as Error).message)) }
watch(tab, value => {
  if (value !== 'run_detail') {
    ++detailRequest
    detail.value = null
    if(value!=='system' || window.location.hash!=='#/system/strategy')window.location.hash = '/' + paths[value]
  }
  if (['accounts','overview','schedules','queue','system','run_detail'].includes(value)) void refresh().catch(() => {})
})
onMounted(async () => {
  window.addEventListener('auth-expired', expire)
  window.addEventListener('hashchange', routeChanged)
  try {
    await bootstrapShare()
    const status = await api<AuthStatus>('/auth/status')
    authenticated.value = status.authenticated
    authRequired.value = status.auth_required
    if (!isLauncher && authenticated.value) {
      ;[tasks.value, routineCatalog.value] = await Promise.all([api<Task[]>('/tasks'), api('/routine/catalog')])
      await refresh()
      void loadUpdateStatus()
      await readRoute()
    }
  } catch (e) {
    bootError.value = (e as Error).message
    message.error(bootError.value)
  } finally {
    booting.value = false
  }
  if (isLauncher) return
  if (!shareId && typeof BroadcastChannel !== 'undefined') {
    consoleChannel = new BroadcastChannel('cloud-nte-inspection')
    consoleChannel.onmessage = () => { void refresh().catch(() => {}) }
  }
  document.addEventListener('visibilitychange', resumeDashboard)
  poll = setInterval(() => refresh(true).catch(() => {}), 2500)
})
onBeforeUnmount(() => {
  ++detailRequest; ++refreshRequest; clearInterval(poll)
  consoleChannel?.close()
  document.removeEventListener('visibilitychange', resumeDashboard)
  window.removeEventListener('auth-expired', expire)
  window.removeEventListener('hashchange', routeChanged)
})
</script>
<template>
  <div v-if="booting" class="boot">正在连接 Cloud NTE…</div>
  <section v-else-if="!authenticated && shareId" class="panel" style="max-width:560px;margin:15vh auto">
    <h1>账号链接无法访问</h1>
    <p class="helper">{{ bootError || '请使用完整的长期链接重新进入，或向账号管理者索取新链接。' }}</p>
  </section>
  <div v-else-if="!authenticated" class="login-page">
    <div class="login-form panel">
      <div class="login-theme-row">
        <div class="brand"><span class="brand-mark">N</span>云异环</div>
        <ThemePicker />
      </div>
      <h2>进入控制台</h2>
      <p>输入管理口令或访问令牌。</p>
      <NForm @submit.prevent="signIn">
        <NFormItem label="口令或令牌">
          <NInput v-model:value="token" type="password" show-password-on="click" placeholder="输入口令或令牌" :input-props="{ autocomplete: 'current-password' }"/>
        </NFormItem>
        <NButton type="primary" attr-type="submit" block size="large" :loading="busy">登录进入 →</NButton>
      </NForm>
      <div class="login-note">如果通过启动参数开启口令，可在数据目录的 <code>admin-token</code> 文件中查看初始口令。</div>
    </div>
  </div>
  <InspectionLauncher v-else-if="isLauncher" />
  <div v-else class="app-shell">
    <aside class="sidebar" :class="{ expanded: navOpen }" @keydown.esc="navOpen = false">
      <div class="sidebar-head">
        <div class="brand"><span class="brand-mark">N</span><div>CLOUD NTE<small>云异环控制台</small></div></div>
        <button type="button" class="nav-toggle" :aria-expanded="navOpen" aria-controls="workspace-nav" @click="navOpen = !navOpen">{{ navOpen ? '收起导航' : '展开导航' }}</button>
      </div>
      <nav id="workspace-nav" aria-label="工作空间导航">
        <div v-for="group in navGroups" :key="group.name" class="nav-group">
          <div class="nav-label">{{ group.name }}</div>
          <button v-for="item in group.items" :key="item.id" :class="{ selected: area === item.id }" :aria-current="area === item.id ? 'page' : undefined" @click="chooseTab(panelFor(item.id)!)">
            <component :is="item.icon" :size="18" :stroke-width="1.8" aria-hidden="true"/>
            {{ item.label }}<i v-if="item.id === 'records' && waiting.length">{{ waiting.length }}</i>
          </button>
        </div>
      </nav>
      <div class="sidebar-bottom">
        <div class="engine-card"><span class="dot" :class="{ online: engine === '执行引擎在线' }"/>{{ engine }}<small v-if="diagnostics">并发 {{ diagnostics.concurrency || 1 }} · {{ diagnostics.headless ? '无头浏览器' : '有头调试' }}</small></div>
        <button v-if="authRequired" class="logout" @click="signOut">退出管理界面 ↗</button>
        <small v-else>免口令访问</small>
        <small v-if="diagnostics?.version">v{{ diagnostics.version }}</small>
      </div>
    </aside>
    <main>
      <header class="topbar">
        <div class="breadcrumb">工作空间 <span>/</span> {{ title }}</div>
        <div class="topbar-right">
          <button
            v-if="!shareId && updateStatus?.has_update && updateStatus.latest_version"
            type="button"
            class="update-badge"
            @click="updateModalOpen = true"
          >
            <ArrowUpCircle :size="14" aria-hidden="true" />
            新版本 v{{ updateStatus.latest_version }}
          </button>
          <a v-if="!shareId" class="diagnostic-link" href="/console" target="_blank" rel="noopener noreferrer">
            {{ inspecting ? '返回诊断台' : '云诊断台' }}<ArrowUpRight :size="14"/>
          </a>
          <GuideLink :href="tab === 'routine' ? guides.week : guides.home">{{ tab === 'routine' ? '每周计划教程' : '使用手册' }}</GuideLink>
          <span class="local-badge">● {{ shareId ? '账号专属视图' : '主控台' }}</span>
          <ThemePicker />
        </div>
      </header>
      <div class="page-content">
        <div v-if="tab !== 'run_detail'" class="page-heading" :class="{ 'has-views': sections.length }">
          <h1>{{ title }}</h1>
          <nav v-if="sections.length" class="view-switcher" :aria-label="title + '视图'">
            <button
              v-for="view in sections" :key="view.id" type="button"
              :aria-current="tab === view.id ? 'page' : undefined"
              @click="chooseTab(view.id)"
            >
              <component :is="view.icon" :size="16" aria-hidden="true"/>
              {{ view.label }}
              <span v-if="view.id === 'accounts' && needsLogin" class="attention"
                :aria-label="needsLogin + ' 个账号需要重新登录'" :title="needsLogin + ' 个账号需要重新登录'">{{ needsLogin }}</span>
            </button>
          </nav>
          <NButton v-if="tab==='accounts' && !shareId && accounts.length" type="primary" :disabled="busy" @click="editAccount()">＋ 添加账号</NButton>
          <NButton v-if="tab==='schedules'" type="primary" @click="openSchedule()">＋ 添加计划</NButton>
        </div>

        <NoticeBar v-if="!shareId && area === 'workspace'"/>
        <div v-if="!shareId && inspection?.id" class="diagnostic-bar" role="status">
          <b>{{ inspected?.name || '游戏账号' }} · {{ inspectionLabels[inspection.phase] }}</b>
          <span>同一账号的定时任务会排队，其他账号可正常运行。</span>
          <a class="diagnostic-link" href="/console" target="_blank" rel="noopener noreferrer">打开诊断台<ArrowUpRight :size="14"/></a>
          <NButton size="small" :disabled="busy || inspection.phase === 'stopping'" @click="stopInspection">结束诊断</NButton>
        </div>
        <NAlert v-if="diagnostics && !diagnostics.browser_installed" type="warning" style="margin-bottom:16px">浏览器运行时尚未就绪，请先完成运行时安装再启动登录。</NAlert>
        <NAlert v-if="queueStats?.current && tab!=='accounts'" type="info" style="margin-bottom:16px">
          {{ queueStats.current.node }} 官方队列：第 {{ queueStats.current.position ?? '—' }} / {{ queueStats.current.total ?? '—' }} 名，已等待 {{ Math.floor(queueStats.current.wait_seconds / 60) }} 分钟。
          <NButton text type="primary" @click="chooseTab('queue')">查看排队统计 →</NButton>
        </NAlert>

        <section v-if="tab === 'accounts'" class="account-workspace">
          <div v-if="accounts.length" class="status-strip">
            <span>启用账号 <b>{{accountOptions.length}} / {{accounts.length}}</b></span>
            <span>正在运行 <b>{{activeRuns.length}}</b></span>
            <span>今日日常完成 <b>{{dailyCompleted}} / {{dailyTotal}}</b></span>
            <NButton :type="queueStats?.current?'warning':'default'" secondary size="small" @click="chooseTab('queue')">
              {{queueStats?.current?'云端排队 · 第 '+(queueStats.current.position??'—')+' / '+(queueStats.current.total??'—')+' 名':'云端暂无排队'}} →
            </NButton>
          </div>
          <section v-if="activeRuns.length" class="panel parallel-runs">
            <h2>正在运行</h2>
            <div v-for="run in activeRuns" :key="run.id" class="parallel-run">
              <div><b>{{name(run.account_id)}} · {{run.plan_name || taskName(run.task_id)}}</b>
                <p>{{metricsFor(run.id)?.task_phase?.message || '正在准备执行'}}</p></div>
              <NButton secondary type="primary" size="small" @click="openDetail(run)">查看实时画面</NButton>
              <NButton secondary type="error" size="small" :disabled="busy" @click="runAction(run,'cancel')">停止</NButton>
            </div>
          </section>
          <div v-if="accounts.length" class="section-title">
            <h2>账号列表 <span class="count">{{ accounts.length }}</span></h2>
          </div>
          <div v-if="!accounts.length && !shareId" class="panel welcome">
            <Gamepad2 :size="36" aria-hidden="true"/>
            <h2>添加第一个游戏账号</h2>
            <p>登录云游戏后，在「执行计划」里套用推荐预设。预览并保存后，再按自己的时间安排日常。</p>
            <NButton type="primary" :disabled="busy" @click="editAccount()">＋ 添加账号</NButton>
          </div>
          <NEmpty v-else-if="!accounts.length" description="暂无可用账号" style="padding:56px"/>
          <div v-else class="account-grid">
            <article v-for="account in accounts" :key="account.id" class="account-card" :class="{ active: !!activeRunFor(account) || inConsole(account) }">
              <div class="account-top">
                <div class="account-identity">
                  <div class="avatar">{{ account.name.slice(0, 1) }}</div>
                  <div>
                    <h3>{{ account.name }}</h3>
                    <div v-if="account.note" class="account-uid">{{ account.note }}</div>
                  </div>
                </div>
                <NTag :type="statusType(account.enabled ? account.auth_status : 'unknown')" size="small" :bordered="false">
                  {{ account.enabled ? (statusLabels[account.auth_status] || account.auth_status) : '已停用' }}
                </NTag>
              </div>

              <div class="account-actions">
                <NButton v-if="account.auth_status!=='ready'" type="primary" size="small" :disabled="!account.enabled || busy || inConsole(account) || !!activeRunFor(account)" @click="openRoutineTask(account.id, 'login')">登录</NButton>
                <NButton size="small" :type="account.auth_status==='ready'?'primary':'default'" :disabled="!account.enabled || busy || inConsole(account) || !!activeRunFor(account)" @click="compose(account.id)">运行</NButton>
                <NButton v-if="!shareId && tasks.some(t => t.id === 'manual_play')" size="small" secondary :disabled="busy || !account.enabled || inConsole(account) || account.auth_status !== 'ready' || (!!manualRun(account) && manualRun(account)?.task_id !== 'manual_play')" @click="openManual(account)">
                  {{ manualRun(account)?.task_id === 'manual_play' ? '回到手动游玩' : '手动游玩' }}
                </NButton>
              </div>

              <p v-if="account.enabled && account.auth_status !== 'ready' && !activeRunFor(account) && !inConsole(account)" class="helper">
                {{ account.auth_status === 'required' ? '登录已过期，请重新登录云游戏。' : '先登录云游戏，再查看云时长和安排日常。' }}
              </p>
              <AccountBalance v-if="account.auth_status === 'ready' || account.cloud_balance" :balance="account.cloud_balance" :refreshing="activeRunFor(account)?.task_id === 'cloud_balance'"
                :disabled="busy || !account.enabled || !account.expected_uid || account.auth_status === 'required' || inConsole(account) || !!activeRunFor(account)" @refresh="refreshBalance(account)"/>

              <StaminaBalance v-if="account.auth_status === 'ready' || account.stamina" :reading="account.stamina"/>
              <div v-if="inConsole(account) && inspection" class="account-live-box running">
                <strong>云诊断台 · {{ inspectionLabels[inspection.phase] }}</strong>
                <p v-if="inspection.expires_at">预计结束于 {{ timeLabel(inspection.expires_at) }}</p>
                <p v-else-if="inspection.phase === 'ready'">会话不限时 · {{ timeLabel(inspection.started_at) }} 启动</p>
                <p v-else>{{ inspection.phase === 'stopping' ? '正在释放账号' : '正在核对可用云时长' }}</p>
              </div>
              <div v-else-if="activeRunFor(account)" class="account-live-box running">
                <div class="account-live-head">
                  <strong>{{ activeRunFor(account)!.plan_name || taskName(activeRunFor(account)!.task_id) }}</strong>
                  <NTag size="tiny" :type="statusType(activeRunFor(account)!.status)" :bordered="false">
                    {{ statusLabels[activeRunFor(account)!.status] }}
                  </NTag>
                </div>
                <p>开始于 {{ timeLabel(activeRunFor(account)!.started_at || activeRunFor(account)!.created_at) }}
                  <span v-if="metricsFor(activeRunFor(account)!.id)?.tree_rss_mb"> · {{ Math.round(metricsFor(activeRunFor(account)!.id).tree_rss_mb) }} MB</span>
                </p>
                <NButton v-if="activeRunFor(account)!.status==='queued'" size="small" text @click="openDetail(activeRunFor(account)!)">查看排队详情</NButton>
              </div>

              <div v-else-if="latestFinishedFor(account) || account.auth_status === 'ready'" class="account-live-box">
                <div class="account-live-head">
                  <strong>{{ latestFinishedFor(account) ? (latestFinishedFor(account)!.plan_name || taskName(latestFinishedFor(account)!.task_id)) : '当前空闲' }}</strong>
                  <NTag v-if="latestFinishedFor(account)" size="tiny" :type="statusType(latestFinishedFor(account)!.status)" :bordered="false">
                    {{ statusLabels[latestFinishedFor(account)!.status] }}
                  </NTag>
                </div>
                <p v-if="latestFinishedFor(account)">
                  {{ timeLabel(latestFinishedFor(account)!.finished_at || latestFinishedFor(account)!.created_at) }}
                  · <NButton text size="tiny" type="primary" @click="openDetail(latestFinishedFor(account)!)">回看详情</NButton>
                </p>
              </div>

              <NAlert v-if="account.protagonist_suggestion && !account.protagonist_name" type="info">
                识别到光属性队员「{{ account.protagonist_suggestion }}」，是你的主角吗？
                <NButton text type="primary" :disabled="busy || inConsole(account) || !!activeRunFor(account)" @click="bindProtagonist(account)">一键绑定为主角</NButton>
              </NAlert>
              <div class="account-links">
                <a v-if="!shareId && (!inspecting || inConsole(account))" class="diagnostic-link" :href="'/console?account=' + account.id" target="_blank" rel="noopener noreferrer">{{ inConsole(account) ? '返回诊断' : '诊断' }}<ArrowUpRight :size="13"/></a>
                <NButton text size="small" type="primary" @click="openWeek({accountId:account.id})">执行计划</NButton>
                <NButton v-if="!shareId" text size="small" @click="redeemAccountId=account.id">兑换码中心 <NTag size="tiny" type="success" :bordered="false">可兑换 {{account.redeemable_count ?? 0}}</NTag></NButton>
                <NButton text size="small" @click="editAccount(account)">账号设置</NButton>
              </div>
            </article>
          </div>
        </section>

        <TaygedoPanel v-if="tab === 'taygedo' && !shareId"/>
        <CloudQueue v-if="tab === 'queue'" :stats="queueStats" @open="openQueueRun"/>
        <AccountActivityPanel v-if="tab === 'activity'" :accounts="accounts" :runs="runs" :catalog="routineCatalog" @run="openRoutineTask" @open="openQueueRun"/>
        <div v-if="tab === 'routine' || keepWeek" v-show="tab === 'routine'">
          <WeekPlanner :accounts="accounts" :target="planTarget" @dirty="v => weekDirty = v" @compose="compose" @open="openDetail" @saved="refresh"/>
        </div>
        <RunComposer v-if="composer" :accounts="accounts" :account-id="composer.accountId" :previous="composer.previous" @plan="id=>{composer=undefined;openWeek({accountId:id})}" @close="composer = undefined" @open="composed"/>

        <section v-if="tab === 'schedules'" class="panel">
          <div class="section-title"><h2>自动运行时间表</h2></div>
          <NEmpty v-if="!visibleSchedules.length" description="在每周计划中为时段设置时间后，会显示在这里"/>
          <div v-else class="table-wrap">
            <table>
              <thead><tr><th>账号 / 任务</th><th>时间规则</th><th>下次运行</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="s in visibleSchedules" :key="s.id">
                  <td><b>{{ name(s.account_id) }}</b><small>{{ s.plan_name || taskName(s.task_id) }}</small></td>
                  <td>{{ scheduleLabel(s.cron) }}<small>{{ s.timezone }}</small></td>
                  <td>{{ nextTime(s) }}</td>
                  <td>{{ s.enabled ? '已开启' : '已停用' }}</td>
                  <td><NButton text type="primary" @click="openSchedule(s)">{{ s.task_id === 'routine_plan' ? '编辑时段' : '查看规则' }}</NButton></td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <RunHistoryTable v-if="tab === 'runs'" :accounts="accounts" :tasks="tasks"
                         :overview="false" :recent="recent" :busy="busy" :revision="historyRevision"
                         @all="tab = 'runs'" @open="openDetail" @remove="deleteQueuedRun"/>

        <SystemSettingsView
          v-if="tab === 'system'"
          :catalog="routineCatalog" :diagnostics="diagnostics"
          :update-status="updateStatus"
          :active-run-id="active?.id"
          :active-metrics="metricsFor(active?.id)"
          :tasks="tasks"
          :busy="busy"
          :share-mode="!!shareId"
          @saved="settingsSaved"
          @open-task="openTask"
          @update-status="updateStatus = $event"
          @open-update-modal="updateModalOpen = true"
        />

        <section v-if="tab === 'run_detail' && detail" class="panel run-detail-page">
          <div style="display:flex;gap:12px;margin-bottom:14px">
            <NButton text type="primary" @click="tab = 'accounts'">← 返回工作台</NButton>
            <NButton text @click="tab = 'runs'">查看任务列表</NButton>
          </div>
          <div class="detail-stack">
            <div class="detail-heading">
              <div>
                <h3>{{ detail.plan_name || taskName(detail.task_id) }} · {{ name(detail.account_id) }}</h3>
                <p>{{ timeLabel(detail.started_at || detail.created_at) }}<span v-if="elapsed != null"> · 已用时 {{ durationLabel(elapsed) }}</span>
                   <span v-if="detail.finished_at"> · 结束于 {{ timeLabel(detail.finished_at) }}</span></p>
                <p v-if="detail.result_expires_at && !detail.result_expired">结果保留至 {{ timeLabel(detail.result_expires_at) }}</p>
                <p v-if="detail.status === 'running'">当前阶段：{{ currentPhase || '正在准备执行' }}</p>
              </div>
              <div class="detail-actions">
                <NTag :type="statusType(detail.status)" :bordered="false">{{ statusLabels[detail.status] }}</NTag>
                <NButton v-if="detail.status === 'queued'" type="error" secondary :disabled="busy" :loading="busy" @click="deleteQueuedRun(detail)">删除排队</NButton>
                <NButton v-else-if="detail.status === 'running'" type="error" secondary :disabled="busy" :loading="busy" @click="runAction(detail, 'cancel')">停止任务</NButton>
                <NButton v-else-if="!detail.result_expired" :disabled="busy" :loading="busy" @click="runAction(detail, 'retry')">重新检查并重试</NButton>
                <NButton v-if="detail.plan_name && !detail.result_expired" :disabled="!accounts.find(a => a.id === detail?.account_id)?.enabled" @click="compose(detail.account_id, detail)">按此次配置再编排</NButton>
              </div>
            </div>

            <NAlert v-if="detail.status === 'waiting_login'" type="warning">登录状态已过期，请回工作台点击「登录」，完成后重新运行。</NAlert>

            <div class="detail-stage">
              <template v-if="detail.status === 'running'">
                <LiveSession v-if="['login', 'manual_play'].includes(detail.task_id)" :key="detail.id" :run-id="detail.id" :game-mode="detail.task_id === 'manual_play'" editable/>
                <ReadOnlyPreview v-else :key="detail.id" :run-id="detail.id" :control-supported="diagnostics?.control_protocol === 2"/>
              </template>
              <div v-else-if="detail.status === 'queued'" class="ended-banner">{{ engine === '执行引擎在线' ? '任务正在排队，开始后此处将显示实时画面。' : engine + '，请检查服务和调度状态。' }}</div>
              <div v-else-if="detail.result_expired" class="ended-banner">执行结果已超过保留期。</div>
              <div v-else class="ended-banner">任务已结束，可以查看执行结果或下载本次保存的诊断文件。</div>
            </div>

            <div :key="detail.id" class="record-pane">
              <div class="record-tabs" role="tablist">
                <button v-for="item in recordTabs" :key="item" role="tab" :aria-selected="recordTab === item" @click="recordTab = item">{{ item }}</button>
              </div>
              <RunLogBrowser v-if="recordTab === '执行日志' || recordTab === '诊断日志'" :key="recordTab" :run-id="detail.id"
                             :channel="recordTab === '执行日志' ? 'execution' : 'diagnostic'" :active="['queued', 'running'].includes(detail.status)"
                             @phase="logPhase = $event"/>
              <RunFiles v-if="recordTab === '录像与导出'" :run-id="detail.id" :status="detail.status"/>
              <template v-if="recordTab === '执行结果'">
                <RunReport v-if="detail.result" :run-id="detail.id" :result="detail.result"/>
                <p v-else-if="!detail.result_expired" class="helper">任务结束后显示结算和逐项结果。</p>
              </template>
              <RunPerformance v-if="recordTab === '性能'" :run-id="detail.id" :result="detail.result || {}" :current="metricsFor(detail.id)"/>
            </div>
          </div>
        </section>

        <footer>Cloud NTE · 私有控制台<span>国服官方云游戏版</span></footer>
      </div>
    </main>
  </div>

  <RedeemCenter v-if="redeemAccount && !shareId" :account="redeemAccount" :active-run-id="activeRunFor(redeemAccount)?.id"
                @close="redeemAccountId=null" @changed="refresh()"/>
  <SystemUpdateModal
    v-if="!shareId && updateStatus"
    v-model:show="updateModalOpen"
    :status="updateStatus"
    @updated="updateStatus = $event"
    @open-settings="chooseTab('system')"
  />
  <NModal v-model:show="accountModal" preset="card" @after-leave="clearAccountEditor" :title="editing ? '账号设置 · '+editing.name : '添加账号'" :content-style="{maxHeight:'76dvh',overflowY:'auto'}" :style="{width:editing?'850px':'460px',maxWidth:'94vw'}">
    <nav v-if="editing" class="section-nav">
      <NButton v-for="item in ['基本信息','常用模块默认','高级参数覆盖','通知与分享']" :key="item" size="small" :type="accountSection===item?'primary':'default'" @click="accountSection=item">{{item}}</NButton>
    </nav>
    <template v-if="accountSection==='基本信息'">
    <StaminaBalance v-if="editing?.stamina" :reading="editing.stamina"/>
    <NForm>
      <NFormItem label="账号名称"><NInput v-model:value="accountForm.name" placeholder="例如：主账号" maxlength="80"/></NFormItem>
      <NFormItem label="主角（零）游戏昵称（可选）"><NInput v-model:value="accountForm.protagonist_name" :maxlength="40" placeholder="填游戏内显示的名字，自动匹配零的战斗档案"/></NFormItem>
      <NFormItem label="备注（可选）"><NInput v-model:value="accountForm.note" :maxlength="200" placeholder="例如常用角色或账号用途"/></NFormItem>
      <NFormItem label="登录手机号（可选，自动填入官方登录框）"><NInput v-model:value="accountForm.login_phone" placeholder="11 位手机号" :maxlength="11" :input-props="{ inputmode: 'tel', autocomplete: 'tel' }"/></NFormItem>
      <NFormItem label="启用账号"><NSwitch v-model:value="accountForm.enabled"/></NFormItem>
      <NCheckbox v-model:checked="accountForm.redeem_play_card">云游戏自动兑换畅玩卡 / 礼包</NCheckbox>
      <p class="helper">运行「云游戏检查」时直接领取官网免费赠品，不购买或续费。关闭后按临期礼包设置执行。已保存的时段沿用原配置。</p>
    </NForm>
    <div class="account-editor-actions" :class="{ editing }">
      <NButton type="primary" :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount()">保存账号</NButton>
      <NButton secondary type="primary" :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount(true)">{{editing?'保存并重新登录':'保存并登录'}}</NButton>
      <NButton v-if="editing && !shareId" class="delete-account" text type="error" :disabled="busy"
        @click="confirmAccountDeletion(editing, dialog, message, accountDeleted)">
        <template #icon><Trash2 :size="16" aria-hidden="true"/></template>删除账号
      </NButton>
    </div>
    </template>
    <template v-else-if="editing">
      <div v-if="accountSection==='常用模块默认'">
        <p class="helper">设置新增时段和临时运行的默认参数。已保存的时段保留原有模块配置。</p>
        <div class="section-nav">
          <NButton v-for="[kind,label] in [['stamina','清体力'],['overworld_v2','锄大地 v2'],['cloud_check','云游戏检查'],['gifts','赠礼']]" :key="kind" :disabled="busy" @click="openAccountDefaults(editing!,kind)">{{label}}</NButton>
          <NButton secondary type="primary" :loading="busy" @click="openAccountDefaults(editing)">全部模块 →</NButton>
        </div>
      </div>
      <AdvancedSettings v-else-if="accountSection==='高级参数覆盖'" :account-id="editing.id" :catalog="routineCatalog" @saved="refresh()"/>
      <template v-else>
        <NButton v-if="!shareId && !shareTarget" secondary type="primary" @click="shareTarget=editing">管理账号专属分享链接</NButton>
        <AccountShare v-if="shareTarget && !shareId" :account-id="editing.id" :name="editing.name" @close="shareTarget = null"/>
        <NotificationSettings :key="editing.id" :account-id="editing.id" :account-name="editing.name"/>
      </template>
    </template>
  </NModal>
  <WeekModules v-if="defaultsEditor" mode="account" :initial-kind="defaultsEditor.kind" :account-name="defaultsEditor.account.name" :week="defaultsEditor.week"
    :catalog="defaultsEditor.catalog" :targets="{ ...routineCatalog, accountId: defaultsEditor.account.id }" :save-default="saveAccountDefault" @close="defaultsEditor = undefined"/>

  <NModal v-model:show="taskModal" preset="card" title="开发与诊断工具" style="width:540px;max-width:94vw">
    <NForm :disabled="busy">
      <NFormItem label="账号"><NSelect v-model:value="selectedAccount" :options="accountOptions" placeholder="选择账号"/></NFormItem>
      <NFormItem label="任务"><NSelect :value="selectedTask" :options="taskOptions" @update:value="changeTask"/></NFormItem>
      <p class="helper">{{task?.description}}</p>
      <TaskParameters v-model="params" :task="task"/>
      <NAlert v-if="selectedTask === 'browser_probe'" type="warning" style="margin-bottom:16px">探针会进入云游戏并使用时长。输入测试会移动角色，请先将角色置于安全场景。</NAlert>
    </NForm>
    <NButton type="primary" block style="margin-top:20px" :loading="busy" :disabled="!selectedAccount" @click="submitTask">立即运行</NButton>
  </NModal>
  <ScheduleEditor v-if="scheduleModal" :schedule="scheduleEdit" :account-id="scheduleAccount" :accounts="accounts" :tasks="tasks" :busy="busy" @close="scheduleModal = false" @save="saveSchedule"/>
</template>

<style scoped>
.page-heading.has-views {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr) max-content;
  align-items: center;
  gap: 20px;
  margin-bottom: 20px;
}
.has-views h1 {
  margin: 0;
  line-height: 1.3;
}
.view-switcher {
  justify-self: start;
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  width: max-content;
  max-width: 100%;
  padding: 4px;
  gap: 4px;
  border-radius: 12px;
  background: var(--border);
  background: color-mix(in srgb, var(--border) 68%, var(--surface-muted));
}
.view-switcher button {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 0 16px;
  min-width: 0;
  min-height: 36px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 14px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
}
.view-switcher button:hover {
  background: var(--surface-muted);
  color: var(--text);
}
.view-switcher button[aria-current] {
  color: white;
  color: light-dark(var(--accent), white);
  font-weight: 600;
  background: var(--accent);
  background: light-dark(var(--surface), var(--accent));
  box-shadow: 0 1px 3px rgb(15 23 42 / 14%), 0 1px 1px rgb(15 23 42 / 6%);
}
.view-switcher button:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}
@media (min-width: 721px) and (max-width: 820px) {
  .page-heading.has-views { gap: 12px; }
  .view-switcher button { padding: 0 8px; }
}
@media (max-width: 600px) {
  .page-heading.has-views {
    grid-template-columns: 1fr auto;
    grid-template-rows: minmax(34px, auto) auto;
    gap: 12px;
    margin-bottom: 14px;
  }
  .has-views h1 { font-size: 22px; }
  .view-switcher {
    grid-area: 2 / 1 / 3 / -1;
    width: 100%;
  }
  .view-switcher button {
    padding: 0 4px;
    gap: 5px;
    min-height: 40px;
  }
}
@media (max-width: 359px) {
  .view-switcher svg { display: none; }
}
.parallel-runs{margin-bottom:20px}.parallel-run{display:flex;align-items:center;gap:18px;padding:14px 0;border-bottom:1px solid var(--border)}.parallel-run>div{flex:1}.parallel-run p{font-size:12px;color:var(--muted);margin-top:4px}.parallel-run>span{font-size:12px;color:var(--text-secondary)}.heading-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.sidebar-head .brand { white-space: nowrap; }
.attention {
  border-radius: 12px; padding: 1px 6px; background: #ffedd5; color: #9a3412;
  font-size: 12px; font-weight: 600;
}
.welcome {
  display: grid; justify-items: center; gap: 14px; text-align: center; padding: clamp(32px, 7vw, 76px) 22px;
}
.welcome svg { color: var(--accent); }
.welcome p { max-width: 32em; margin: 0 0 8px; color: var(--text-secondary); line-height: 1.8; }
.section-nav{display:flex;flex-direction:row;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:18px;padding:5px;background:var(--surface-muted);border:1px solid var(--border);border-radius:14px;width:max-content;max-width:100%}
.section-nav .n-button{min-width:112px}
.account-editor-actions{display:grid;gap:10px}
.delete-account{margin-right:auto;min-height:34px}
@media(min-width:601px){.account-editor-actions.editing{display:flex;flex-direction:row-reverse;align-items:center}}
.status-strip{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px}
.status-strip{padding:16px 20px;background:var(--surface);border:1px solid var(--border);border-radius:14px;align-items:center;justify-content:space-between;color:var(--text-secondary);font-size:13px}
.status-strip b{font-size:18px;color:var(--text);margin-left:6px}
.parallel-run{flex-wrap:wrap;overflow-wrap:anywhere}
.parallel-run>div{min-width:min(220px,100%)}
@media(max-width:600px){.status-strip{display:grid;grid-template-columns:1fr 1fr;padding:12px}.status-strip span{display:grid}.status-strip b{margin:0}.parallel-run>div{min-width:100%}.section-nav{gap:5px;width:100%;overflow-x:auto;flex-wrap:nowrap}.section-nav .n-button{min-width:0;flex:1;padding-inline:6px;white-space:nowrap}}
.diagnostic-link { display: inline-flex; align-items: center; gap: 3px; color: var(--text-secondary); text-decoration: none; font-size: 13px; white-space: nowrap }
.diagnostic-link:hover { color: var(--accent); text-decoration: underline }
.topbar .diagnostic-link { padding: 6px 9px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface) }
.topbar .update-badge { display: inline-flex; align-items: center; gap: 5px; padding: 6px 10px; border: 1px solid var(--accent-border); border-radius: 999px; background: var(--accent-soft); color: var(--accent); font-size: 12.5px; font-weight: 600; white-space: nowrap; transition: background-color 0.15s ease, border-color 0.15s ease }
.topbar .update-badge:hover { background: var(--surface-hover); border-color: var(--accent) }
.diagnostic-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; background: var(--surface); border: 1px solid var(--border); border-left: 3px solid var(--accent); border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; font-size: 13px }
.diagnostic-bar span { color: var(--muted); flex: 1 0 min(100%, 245px) }
.diagnostic-bar b { overflow-wrap: anywhere }
@media(max-width: 650px) { .topbar-right .local-badge { display: none } }
</style>
