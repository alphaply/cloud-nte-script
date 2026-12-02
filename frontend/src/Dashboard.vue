<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NForm, NFormItem, NInput, NInputNumber, NModal, NSelect, NSwitch, NTag, useMessage, useDialog } from 'naive-ui'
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
import type { WeekPlan, WeekTarget } from './weekPlan'
import type { ModuleCatalog } from './plans'
import WeekModules from './WeekModules.vue'
import AccountBalance from './AccountBalance.vue'
import NotificationSettings from './NotificationSettings.vue'
import SystemPerformance from './SystemPerformance.vue'
import RunPerformance from './RunPerformance.vue'
import RunReport from './RunReport.vue'
import RunFiles from './RunFiles.vue'
import RunTimeline from './RunTimeline.vue'
import { diagnosticEvent, durationLabel, loadRunEvents, mergeRunEvents } from './runPresentation'
import AccountActivityPanel from './AccountActivity.vue'
import AccessSettings from './AccessSettings.vue'
import AccountShare from './AccountShare.vue'
import ThemePicker from './ThemePicker.vue'

const message = useMessage(), dialog = useDialog()
const authenticated = ref(false), booting = ref(true), token = ref(''), busy = ref(false)
const authRequired = ref(true), shareTarget = ref<Account | null>(null), bootError = ref('')
const tab = ref('accounts'), accounts = ref<Account[]>([]), runs = ref<Run[]>([]), schedules = ref<Schedule[]>([]), tasks = ref<Task[]>([]), diagnostics = ref<any>(null)
const accountModal = ref(false), accountEdit = ref<string | null>(null), accountForm = ref({ name: '', note: '', login_phone: '', enabled: true })
const taskModal = ref(false), developerTask = ref(false), quickDaily = ref(false), selectedAccount = ref<string | null>(null), selectedTask = ref('daily_routine'), params = ref<Record<string, any>>({})
const scheduleModal = ref(false), scheduleEdit = ref<Schedule | null>(null), scheduleAccount = ref<string | null>(null)
const planTarget = ref<WeekTarget | null>(null), weekDirty = ref(false)
const defaultsEditor = ref<{ account: Account; week: WeekPlan; catalog: ModuleCatalog }>()
const navOpen = ref(false)
const notifyAccount = ref<Account>()
const composer = ref<{ accountId: string; previous?: Run }>()
const quickLauncher = ref<Account | null>(null)
const quickMode = ref<'stamina' | 'bagel' | 'overworld' | 'overworld_v2' | 'mail'>('stamina')
const quickTarget = ref({ category: 'coins', target_name: '硬币记', runs: 2 })
const quickDoubleClaim = ref(true)
const quickCultivation = ref(false)
const routineCatalog = ref<any>(null)
const keepWeek = ref(false)
const detail = ref<Run | null>(null), logEvents = ref<RunEvent[]>([])
const queueStats = ref<QueueStats | null>(null)
let poll: ReturnType<typeof setInterval> | undefined, stream: EventSource | null = null
const recordTabs = ['执行日志', '诊断日志', '执行结果', '录像与导出', '性能'] as const
const recordTab = ref<typeof recordTabs[number]>('执行日志')
const currentPhase = computed(() => {
  const live = detail.value?.status === 'running' && metricsFor(detail.value.id)?.task_phase?.message
  if (live) return live
  const latest = [...logEvents.value].reverse()
  return latest.find(e => e.details.task_phase)?.message || latest.find(e => !diagnosticEvent(e))?.message
})
const elapsed = computed(() => detail.value?.started_at == null ? null :
  (detail.value.finished_at ?? Date.now() / 1000) - detail.value.started_at)
let detailRequest = 0
let flushLogs: ReturnType<typeof setTimeout> | undefined
const navGroups = [
  { name: '账号与计划', items: [
    { id: 'accounts', label: '账号控制台', icon: '◎' },
    { id: 'routine', label: '每周计划', icon: '☷' },
    { id: 'schedules', label: '自动运行', icon: '◷' },
  ] },
  { name: '运行记录', items: [
    { id: 'overview', label: '运行总览', icon: '◈' },
    { id: 'runs', label: '任务与日志', icon: '≡' },
    { id: 'queue', label: '云端排队', icon: '⋯' },
    { id: 'activity', label: '执行统计', icon: '▤' },
  ] },
  ...(!shareId ? [{ name: '管理', items: [{ id: 'system', label: '系统设置', icon: '⚙' }] }] : []),
]
const tabs = navGroups.flatMap(group => group.items)
const title = computed(() => tab.value === 'run_detail' ? '执行详情' : tabs.find(t => t.id === tab.value)?.label)
const visibleSchedules = computed(() => schedules.value.filter(s => !['cloud_time', 'cloud_management'].includes(s.task_id)).sort((a, b) => (a.next_run_at ?? Infinity) - (b.next_run_at ?? Infinity)))
const upcoming = computed(() => visibleSchedules.value.filter(s => s.enabled && s.next_run_at).slice(0, 3))
const activeRuns = computed(() => runs.value.filter(r => r.status === 'running'))
const active = computed(() => activeRuns.value[0])
function metricsFor(id?: string) { return diagnostics.value?.workers?.find((w: any) => w.run_id === id)?.metrics }
async function settingsSaved() { const status = await api<AuthStatus>('/auth/status'); authRequired.value = status.auth_required; await refresh() }
const waiting = computed(() => runs.value.filter(r => r.status === 'queued'))
const accountOptions = computed(() => accounts.value.filter(a => a.enabled).map(a => ({ label: a.name, value: a.id })))
const taskOptions = computed(() => (developerTask.value ? tasks.value.filter(t => !commonTasks(tasks.value).includes(t) && t.id !== 'login' && t.id !== 'routine_plan') : commonTasks(tasks.value)).map(t => ({ label: t.name, value: t.id })))
const task = computed(() => tasks.value.find(t => t.id === selectedTask.value))
const verifiedTargetOptions = computed(() => {
  const info = routineCatalog.value?.target_info || {}
  const items: { label: string; value: string }[] = []
  for (const [cat, entries] of Object.entries<any>(info)) {
    for (const [name, meta] of Object.entries<any>(entries)) {
      if (meta.support_state === 'verified') {
        items.push({
          value: `${cat}::${name}`,
          label: `${name}（${routineCatalog.value?.categories?.[cat] || cat} · ${meta.stamina_cost}体力${meta.supports_double ? '/支持双倍' : ''}）`,
        })
      }
    }
  }
  return items.length ? items : [{ value: 'coins::硬币记', label: '硬币记（40体力/支持双倍）' }]
})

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
async function refresh() {
  if (!authenticated.value) return
  const data = await Promise.all([api<Account[]>('/accounts'), api<Run[]>('/runs'), api<Schedule[]>('/schedules'), api<any>('/diagnostics'), api<QueueStats>('/queue/stats')])
  ;[accounts.value, runs.value, schedules.value, diagnostics.value, queueStats.value] = data
  if (detail.value) detail.value = runs.value.find(r => r.id === detail.value?.id) || detail.value
}
async function signIn() {
  await perform(async () => {
    const status = await api<AuthStatus>('/auth/login', 'POST', { token: token.value })
    token.value = ''; authenticated.value = status.authenticated; authRequired.value = status.auth_required
    ;[tasks.value, routineCatalog.value] = await Promise.all([api<Task[]>('/tasks'), api('/routine/catalog')])
    await refresh()
  })
}
async function signOut() { await api('/auth/logout', 'POST'); expire() }
function expire() { authenticated.value = false; authRequired.value = true; detail.value = null; defaultsEditor.value = undefined; notifyAccount.value = undefined; navOpen.value = false; stream?.close() }
function editAccount(account?: Account) { accountEdit.value = account?.id || null; accountForm.value = { name: account?.name || '', note: account?.note || '', login_phone: account?.login_phone || '', enabled: account?.enabled ?? true }; accountModal.value = true }
async function saveAccount(startLogin = false) {
  await perform(async () => {
    const saved = await api<Account>('/accounts' + (accountEdit.value ? '/' + accountEdit.value : ''), accountEdit.value ? 'PUT' : 'POST', {
      ...accountForm.value, login_phone: accountForm.value.login_phone || null
    })
    accountModal.value = false; await refresh(); message.success('账号已保存')
    if (startLogin) { const run = await api<Run>('/runs', 'POST', { account_id: saved.id, task_id: 'login', params: {} }); await openDetail(run) }
    else if (!accountEdit.value) openWeek({ accountId: saved.id, settings: true })
  })
}
function openTask(account?: Account, kind = 'daily_routine', developer = false) {
  selectedAccount.value = account?.id || accountOptions.value[0]?.value || null
  selectedTask.value = kind; developerTask.value = developer; quickDaily.value = false
  params.value = defaults(tasks.value.find(t => t.id === kind)); taskModal.value = true
}
function changeTask(kind: string) { selectedTask.value = kind; params.value = defaults(task.value) }
async function startRun(accountId: string, kind: string, runParams = defaults(tasks.value.find(t => t.id === kind))) {
  const run = await api<Run>('/runs', 'POST', { account_id: accountId, task_id: kind, params: runParams })
  taskModal.value = false; quickLauncher.value = null; message.success('任务已加入队列'); await refresh(); await openDetail(run)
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
  quickLauncher.value = null
  composer.value = { accountId, previous }
}
async function composed(run: Run) {
  composer.value = undefined
  if (tab.value === 'routine' && weekDirty.value) keepWeek.value = true
  message.success('任务已加入队列')
  await refresh()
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
function openAccountDefaults(account: Account) {
  return perform(async () => {
    const [week, catalog] = await Promise.all([api<WeekPlan>('/accounts/' + account.id + '/week-plan'), api<ModuleCatalog>('/modules')])
    defaultsEditor.value = { account, week, catalog }
  })
}
async function saveAccountDefault(kind: string, params: Record<string, any>) {
  const editor = defaultsEditor.value
  if (!editor) return
  editor.week = await api<WeekPlan>('/accounts/' + editor.account.id + '/week-plan', 'PATCH', {
    revision: editor.week.revision, module: { kind, params },
  })
  message.success('已保存到「' + editor.account.name + '」的模块默认值')
}
function latestFinishedFor(account: Account) {
  return runs.value.find(r => r.account_id === account.id && !['running', 'queued'].includes(r.status))
}
function manualRun(account: Account) {
  return activeRunFor(account)
}
function openManual(account: Account) {
  const live = manualRun(account)
  if (live?.task_id === 'manual_play') return openDetail(live)
  return perform(() => startRun(account.id, 'manual_play', {}))
}
function openQuickLauncher(account: Account) {
  quickLauncher.value = account
  quickMode.value = 'stamina'
}
function openQuickWeek(runToday: boolean) {
  const id = quickLauncher.value?.id
  quickLauncher.value = null
  if (id) openWeek({ accountId: id, ...(runToday ? { runToday: true } : {}) })
}
function quickTargetKey(): string {
  return `${quickTarget.value.category}::${quickTarget.value.target_name}`
}
function setQuickTargetKey(value: string) {
  const [category = 'coins', target_name = '硬币记'] = value.split('::')
  quickTarget.value = { ...quickTarget.value, category, target_name }
}
async function runQuickOnce() {
  if (!quickLauncher.value) return
  const accountId = quickLauncher.value.id
  const modulePayload =
    quickMode.value === 'stamina'
      ? {
          kind: 'stamina',
          enabled: true,
          params: {
            prefer_game_cultivation: quickCultivation.value,
            prefer_double_claim: quickDoubleClaim.value,
            default_targets: [
              { category: quickTarget.value.category, target_name: quickTarget.value.target_name, stage: 1, runs: quickTarget.value.runs }
            ],
          },
        }
      : { kind: quickMode.value, enabled: true, params: {} }
  await perform(() => startRun(accountId, 'routine_plan', { modules: [modulePayload] }))
}
function runDaily(account?: Account) {
  const id = account?.id || (accountOptions.value.length === 1 ? accountOptions.value[0]!.value : null)
  if (id) { openWeek({ accountId: id, runToday: true }); return }
  if (!accountOptions.value.length) { editAccount(); return }
  openTask(); quickDaily.value = true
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
async function openDetail(run: Run) {
  tab.value = 'run_detail'; window.location.hash = '/runs/' + run.id
  stream?.close(); stream = null; clearTimeout(flushLogs); flushLogs = undefined; detail.value = run; logEvents.value = []
  recordTab.value = !['running', 'queued'].includes(run.status) && run.result ? '执行结果' : '执行日志'
  const request = ++detailRequest
  const current = () => request === detailRequest && detail.value?.id === run.id
  try {
    const after = await loadRunEvents(
      cursor => api<RunEvent[]>(`/runs/${run.id}/events?after=${cursor}`), current,
      events => { logEvents.value = mergeRunEvents(logEvents.value, events) },
    )
    if (after === null || !current()) return
    stream = new EventSource(apiPath(`/runs/${run.id}/stream?after=${after}`))
    const pending: RunEvent[] = []
    stream.addEventListener('log', e => {
      if (!current()) return
      pending.push(JSON.parse((e as MessageEvent).data))
      if (flushLogs === undefined) flushLogs = setTimeout(() => {
        flushLogs = undefined
        if (current()) logEvents.value = mergeRunEvents(logEvents.value, pending.splice(0))
      }, 150)
    })
  } catch (e) { if (current()) message.error((e as Error).message) }
}
async function runAction(run: Run, action: string) {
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
async function deleteQueuedRun(run: Run) {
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
  if (kind === 'daily_routine') { openWeek({ accountId, runToday: true }); return }
  if (!busy.value) void perform(() => startRun(accountId, kind))
}
async function readRoute() {
  const path = window.location.hash.slice(1)
  const match = path.match(/^\/runs\/([0-9a-f]{32})$/)
  if (match) { if (detail.value?.id !== match[1]) await openDetail(await api<Run>('/runs/' + match[1])); return }
  const page = path.replace(/^\//, '')
  if (page === 'cloud') { openWeek({ settings: true }); return }
  if (tabs.some(t => t.id === page)) chooseTab(page)
}
function routeChanged() { void readRoute().catch(e => message.error((e as Error).message)) }
watch(tab, value => { if (value !== 'run_detail') { detail.value = null; window.location.hash = '/' + value } })
watch(detail, v => { if (!v) { ++detailRequest; stream?.close(); stream = null } })
onMounted(async () => {
  window.addEventListener('auth-expired', expire)
  window.addEventListener('hashchange', routeChanged)
  try {
    await bootstrapShare()
    const status = await api<AuthStatus>('/auth/status')
    authenticated.value = status.authenticated
    authRequired.value = status.auth_required
    if (authenticated.value) {
      ;[tasks.value, routineCatalog.value] = await Promise.all([api<Task[]>('/tasks'), api('/routine/catalog')])
      await refresh()
      await readRoute()
    }
  } catch (e) {
    bootError.value = (e as Error).message
    message.error(bootError.value)
  } finally {
    booting.value = false
  }
  poll = setInterval(() => refresh().catch(() => {}), 2500)
})
onBeforeUnmount(() => {
  clearTimeout(flushLogs); ++detailRequest; clearInterval(poll); stream?.close()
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
      <p>输入系统设置中保存的管理口令。</p>
      <NForm @submit.prevent="signIn">
        <NFormItem label="管理口令">
          <NInput v-model:value="token" type="password" show-password-on="click" placeholder="输入管理口令" :input-props="{ autocomplete: 'current-password' }"/>
        </NFormItem>
        <NButton type="primary" attr-type="submit" block size="large" :loading="busy">登录进入 →</NButton>
      </NForm>
      <div class="login-note">如果通过启动参数开启口令，可在数据目录的 <code>admin-token</code> 文件中查看初始口令。</div>
    </div>
  </div>
  <div v-else class="app-shell">
    <aside class="sidebar" :class="{ expanded: navOpen }" @keydown.esc="navOpen = false">
      <div class="sidebar-head">
        <div class="brand"><span class="brand-mark">N</span><div>CLOUD NTE<small>云异环控制台</small></div></div>
        <button type="button" class="nav-toggle" :aria-expanded="navOpen" aria-controls="workspace-nav" @click="navOpen = !navOpen">{{ navOpen ? '收起导航' : '展开导航' }}</button>
      </div>
      <nav id="workspace-nav" aria-label="工作空间导航">
        <div v-for="group in navGroups" :key="group.name" class="nav-group">
          <div class="nav-label">{{ group.name }}</div>
          <button v-for="item in group.items" :key="item.id" :class="{ selected: tab === item.id || (tab === 'run_detail' && item.id === 'runs') }" :aria-current="tab === item.id ? 'page' : undefined" @click="chooseTab(item.id)">
            <span aria-hidden="true">{{ item.icon }}</span>{{ item.label }}<i v-if="item.id === 'runs' && waiting.length">{{ waiting.length }}</i>
          </button>
        </div>
      </nav>
      <div class="sidebar-bottom">
        <div class="engine-card"><span class="dot online"/>执行引擎在线<small>并发 {{ diagnostics?.concurrency || 1 }} · {{ diagnostics?.headless ? '无头浏览器' : '有头调试' }}</small></div>
        <button v-if="authRequired" class="logout" @click="signOut">退出管理界面 ↗</button>
        <small v-else>免口令访问</small>
        <small>v{{ diagnostics?.version || '0.1.0' }}</small>
      </div>
    </aside>
    <main>
      <header class="topbar">
        <div class="breadcrumb">工作空间 <span>/</span> {{ title }}</div>
        <div class="topbar-right">
          <span class="local-badge">● {{ shareId ? '账号专属视图' : '主控台' }}</span>
          <ThemePicker />
        </div>
      </header>
      <div class="page-content">
        <div v-if="tab !== 'run_detail'" class="page-heading">
          <div>
            <h1>{{ title }}</h1>
          </div>
          <div v-if="!['routine', 'cloud', 'system'].includes(tab)" class="heading-actions">
            <NButton v-if="tab === 'overview' || tab === 'accounts'" secondary :disabled="!accountOptions.length" @click="compose()">多模块编排</NButton>
            <NButton v-if="!['accounts', 'schedules'].includes(tab)" :disabled="busy" @click="openTask()">其他任务</NButton>
            <NButton type="primary" :disabled="busy" @click="tab === 'accounts' ? editAccount(shareId ? accounts[0] : undefined) : tab === 'schedules' ? openSchedule() : runDaily()">
              {{ tab === 'accounts' ? (shareId ? '编辑账号' : '＋ 添加账号') : tab === 'schedules' ? '＋ 添加计划' : '运行日常' }}
            </NButton>
          </div>
        </div>

        <NAlert v-if="diagnostics && !diagnostics.browser_installed" type="warning" style="margin-bottom:16px">浏览器运行时尚未就绪，请先完成运行时安装再启动登录。</NAlert>
        <NAlert v-if="queueStats?.current" type="info" style="margin-bottom:16px">
          {{ queueStats.current.node }} 官方队列：第 {{ queueStats.current.position ?? '—' }} / {{ queueStats.current.total ?? '—' }} 名，已等待 {{ Math.floor(queueStats.current.wait_seconds / 60) }} 分钟。
          <NButton text type="primary" @click="tab = 'queue'">查看排队统计 →</NButton>
        </NAlert>

        <section v-if="tab === 'accounts'" class="account-workspace">
          <div class="section-title">
            <h2>账号列表 <span class="count">{{ accounts.length }}</span></h2>
          </div>
          <NEmpty v-if="!accounts.length" description="还没有账号，先添加一个" style="padding:56px"/>
          <div v-else class="account-grid">
            <article v-for="account in accounts" :key="account.id" class="account-card" :class="{ active: !!activeRunFor(account) }">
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

              <AccountBalance :balance="account.cloud_balance" :refreshing="activeRunFor(account)?.task_id === 'cloud_balance'"
                :disabled="busy || !account.enabled || !account.expected_uid || account.auth_status === 'required' || !!activeRunFor(account)" @refresh="refreshBalance(account)"/>

              <div v-if="activeRunFor(account)" class="account-live-box running">
                <div class="account-live-head">
                  <strong>{{ activeRunFor(account)!.plan_name || taskName(activeRunFor(account)!.task_id) }}</strong>
                  <NTag size="tiny" :type="statusType(activeRunFor(account)!.status)" :bordered="false">
                    {{ statusLabels[activeRunFor(account)!.status] }}
                  </NTag>
                </div>
                <p>开始于 {{ timeLabel(activeRunFor(account)!.started_at || activeRunFor(account)!.created_at) }}
                  <span v-if="metricsFor(activeRunFor(account)!.id)?.tree_rss_mb"> · {{ Math.round(metricsFor(activeRunFor(account)!.id).tree_rss_mb) }} MB</span>
                </p>
                <div class="account-actions" style="margin-top:4px">
                  <NButton size="small" type="primary" @click="openDetail(activeRunFor(account)!)">查看运行</NButton>
                  <NButton v-if="activeRunFor(account)!.status === 'queued'" size="small" type="error" secondary :disabled="busy" @click="deleteQueuedRun(activeRunFor(account)!)">删除排队</NButton>
                  <NButton v-else size="small" type="error" secondary :disabled="busy" @click="runAction(activeRunFor(account)!, 'cancel')">停止任务</NButton>
                </div>
              </div>

              <div v-else class="account-live-box">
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

              <div class="account-actions">
                <NButton size="small" type="primary" :disabled="!account.enabled || busy || !!activeRunFor(account)" @click="openQuickLauncher(account)">运行任务</NButton>
                <NButton v-if="!shareId && tasks.some(t => t.id === 'manual_play')" size="small" secondary :disabled="busy || !account.enabled || account.auth_status !== 'ready' || (!!manualRun(account) && manualRun(account)?.task_id !== 'manual_play')" @click="openManual(account)">
                  {{ manualRun(account)?.task_id === 'manual_play' ? '回到手动游玩' : '手动游玩' }}
                </NButton>
                <NButton size="small" :disabled="!account.enabled || busy" @click="openRoutineTask(account.id, 'login')">登录</NButton>
              </div>

              <div class="account-links">
                <NButton text size="small" type="primary" :disabled="busy" @click="openAccountDefaults(account)">常用配置</NButton>
                <NButton text size="small" @click="notifyAccount = account">通知设置</NButton>
                <NButton text size="small" @click="openWeek({ accountId: account.id })">每周计划</NButton>
                <NButton text size="small" @click="editAccount(account)">编辑账号</NButton>
                <NButton v-if="!shareId" text size="tiny" type="primary" @click="shareTarget = account">分享链接</NButton>
              </div>
            </article>
          </div>
          <AccountShare v-if="shareTarget && !shareId" :account-id="shareTarget.id" :name="shareTarget.name" @close="shareTarget = null"/>
          <NModal :show="!!notifyAccount" preset="card" class="account-notice-modal" :title="'通知设置 · ' + (notifyAccount?.name || '')" @update:show="v => { if (!v) notifyAccount = undefined }">
            <NotificationSettings v-if="notifyAccount" :key="notifyAccount.id" :account-id="notifyAccount.id" :account-name="notifyAccount.name"/>
          </NModal>
          <WeekModules v-if="defaultsEditor" mode="account" :account-name="defaultsEditor.account.name" :week="defaultsEditor.week"
            :catalog="defaultsEditor.catalog" :targets="{ ...routineCatalog, accountId: defaultsEditor.account.id }" :save-default="saveAccountDefault" @close="defaultsEditor = undefined"/>
        </section>

        <template v-if="tab === 'overview'">
          <section v-if="activeRuns.length" class="panel parallel-runs">
            <div class="section-title"><h2>正在运行 · {{ activeRuns.length }} 个账号</h2></div>
            <div v-for="run in activeRuns" :key="run.id" class="parallel-run">
              <div><b>{{ name(run.account_id) }}</b><p>{{ run.plan_name || taskName(run.task_id) }}</p></div>
              <span v-if="metricsFor(run.id)?.tree_rss_mb">{{ Math.round(metricsFor(run.id).tree_rss_mb) }} MB</span>
              <NButton secondary type="primary" @click="openDetail(run)">查看运行</NButton>
            </div>
          </section>
          <OverviewStats :accounts="accounts" :runs="runs" :schedules="schedules" :tasks="tasks" @schedules="tab = 'schedules'"/>
          <div class="overview-grid">
            <section class="panel current-run">
              <div class="section-title"><h2>实时活动</h2></div>
              <template v-if="active">
                <div class="run-orbit running">◈</div>
                <h3>{{ active.plan_name || taskName(active.task_id) }}</h3>
                <p>{{ name(active.account_id) }} · 开始于 {{ timeLabel(active.started_at) }}</p>
                <NButton type="primary" @click="openDetail(active)">进入详情与实时画面</NButton>
              </template>
              <template v-else>
                <div class="run-orbit">◈</div>
                <h3>所有账号当前空闲</h3>
                <p>去账号控制台发起任务，或管理每周计划与整周存档。</p>
                <NButton @click="tab = 'accounts'">返回账号控制台 →</NButton>
              </template>
            </section>
            <section class="panel">
              <div class="section-title"><h2>即将运行</h2><NButton text @click="chooseTab('schedules')">查看时间表 →</NButton></div>
              <NEmpty v-if="!upcoming.length" description="暂无已启用的定时任务"/>
              <button v-for="s in upcoming" :key="s.id" class="upcoming-run" @click="openSchedule(s)">
                <strong>{{ s.plan_name || taskName(s.task_id) }}</strong><span>{{ name(s.account_id) }} · {{ nextTime(s) }} ({{ s.timezone }})</span>
              </button>
            </section>
          </div>
        </template>

        <CloudQueue v-if="tab === 'queue'" :stats="queueStats" @open="openQueueRun"/>
        <AccountActivityPanel v-if="tab === 'activity'" :accounts="accounts" :runs="runs" @run="openRoutineTask" @open="openQueueRun"/>
        <div v-if="tab === 'routine' || keepWeek" v-show="tab === 'routine'">
          <WeekPlanner :accounts="accounts" :target="planTarget" @dirty="v => weekDirty = v" @compose="compose" @open="openDetail" @saved="refresh"/>
        </div>
        <RunComposer v-if="composer" :accounts="accounts" :account-id="composer.accountId" :previous="composer.previous" @close="composer = undefined" @open="composed"/>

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
                  <td><NButton text type="primary" @click="openSchedule(s)">{{ s.task_id === 'routine_plan' ? '查看时段' : '查看规则' }}</NButton></td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-if="tab === 'overview' || tab === 'runs'" class="panel history">
          <div class="section-title">
            <h2>{{ tab === 'overview' ? '最近运行' : '全部任务与日志' }}</h2>
            <NButton v-if="tab === 'overview'" text @click="tab = 'runs'">查看全部 →</NButton>
            <span v-else class="subtle">最近 200 条记录（跨账号回看）</span>
          </div>
          <NEmpty v-if="!runs.length" description="任务开始后，执行记录会显示在这里" style="padding:48px"/>
          <div v-else class="table-wrap">
            <table>
              <thead><tr><th>任务名称</th><th>账号</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="run in (tab === 'overview' ? runs.slice(0, 6) : runs)" :key="run.id">
                  <td><b>{{ run.plan_name || taskName(run.task_id) }}</b><small>{{ run.source === 'schedule' ? '定时触发' : run.source === 'retry' ? '手动重试' : '手动触发' }}</small></td>
                  <td>{{ name(run.account_id) }}</td>
                  <td><NTag :type="statusType(run.status)" size="small" :bordered="false">{{ statusLabels[run.status] || run.status }}</NTag></td>
                  <td>{{ timeLabel(run.created_at) }}</td>
                  <td>
                    <div style="display:flex;gap:10px;align-items:center">
                      <NButton text type="primary" @click="openDetail(run)">详情</NButton>
                      <NButton v-if="run.status === 'queued'" text type="error" :disabled="busy" @click="deleteQueuedRun(run)">删除</NButton>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <template v-if="tab === 'system' && !shareId">
          <div class="settings-grid">
            <section class="panel settings-section"><div class="section-title"><h2>全局通知</h2></div><NotificationSettings/></section>
            <AccessSettings @saved="settingsSaved"/>
          </div>
          <section class="panel" style="margin-top:20px">
            <div class="section-title"><h2>运行环境</h2></div>
            <div class="diagnostic-grid">
              <div><span>应用版本</span><b>{{ diagnostics?.version }}</b></div>
              <div><span>构建提交</span><b>{{ diagnostics?.build_sha }}</b></div>
              <div><span>浏览器版本</span><b>{{ diagnostics?.runtime?.chrome_version || '未安装' }}</b></div>
              <div><span>资源版本</span><b>{{ diagnostics?.runtime?.resource_version || '未安装' }}</b></div>
              <div><span>CPU OCR 模型</span><b>{{ diagnostics?.ocr_installed ? '已就绪' : '未安装' }}</b></div>
              <div><span>执行模式</span><b>{{ diagnostics?.headless ? '无头浏览器' : '有头调试' }} / 并发 {{ diagnostics?.concurrency || 1 }}</b></div>
              <div><span>Python</span><b>{{ diagnostics?.python }}</b></div>
              <div><span>平台</span><b>{{ diagnostics?.platform }}</b></div>
            </div>
          </section>
          <SystemPerformance :run-id="active?.id" :metrics="metricsFor(active?.id)" settings/>
        </template>
        <section v-if="tab === 'system'" class="panel" style="margin-top:20px">
          <details>
            <summary>开发与诊断工具</summary>
            <p class="helper">链路探针用于验证浏览器、视频和输入。</p>
            <div class="heading-actions">
              <NButton v-for="item in tasks.filter(t => !commonTasks(tasks).includes(t) && t.id !== 'login' && t.id !== 'routine_plan')" :key="item.id" :disabled="busy" @click="openTask(undefined, item.id, true)">{{ item.name }}</NButton>
            </div>
          </details>
        </section>

        <section v-if="tab === 'run_detail' && detail" class="panel run-detail-page">
          <div style="display:flex;gap:12px;margin-bottom:14px">
            <NButton text type="primary" @click="tab = 'accounts'">← 返回账号控制台</NButton>
            <NButton text @click="tab = 'runs'">查看任务列表</NButton>
          </div>
          <div class="detail-stack">
            <div class="detail-heading">
              <div>
                <h3>{{ detail.plan_name || taskName(detail.task_id) }} · {{ name(detail.account_id) }}</h3>
                <p>{{ timeLabel(detail.created_at) }}<span v-if="elapsed != null"> · 已用时 {{ durationLabel(elapsed) }}</span></p>
                <p v-if="detail.status === 'running'">当前阶段：{{ currentPhase || '正在准备执行' }}</p>
              </div>
              <div class="detail-actions">
                <NTag :type="statusType(detail.status)" :bordered="false">{{ statusLabels[detail.status] }}</NTag>
                <NButton v-if="detail.status === 'queued'" type="error" secondary :disabled="busy" :loading="busy" @click="deleteQueuedRun(detail)">删除排队</NButton>
                <NButton v-else-if="detail.status === 'running'" type="error" secondary :disabled="busy" :loading="busy" @click="runAction(detail, 'cancel')">停止任务</NButton>
                <NButton v-else :disabled="busy" :loading="busy" @click="runAction(detail, 'retry')">重新检查并重试</NButton>
                <NButton v-if="detail.plan_name" :disabled="!accounts.find(a => a.id === detail?.account_id)?.enabled" @click="compose(detail.account_id, detail)">按此次配置再编排</NButton>
              </div>
            </div>

            <NAlert v-if="detail.status === 'waiting_login'" type="warning">登录状态已过期，请回账号控制台点击「登录」，完成后重新运行。</NAlert>

            <div class="detail-stage">
              <template v-if="detail.status === 'running'">
                <LiveSession v-if="['login', 'manual_play'].includes(detail.task_id)" :key="detail.id" :run-id="detail.id" :game-mode="detail.task_id === 'manual_play'" editable/>
                <ReadOnlyPreview v-else :key="detail.id" :run-id="detail.id" :control-supported="diagnostics?.control_protocol === 2"/>
              </template>
              <div v-else-if="detail.status === 'queued'" class="ended-banner">任务正在队列等待执行，开始后此处将显示实时画面与「暂停并接管」控制。</div>
              <div v-else class="ended-banner">任务已结束，可以查看执行结果或下载本次保存的诊断文件。</div>
            </div>

            <div :key="detail.id" class="record-pane">
              <div class="record-tabs" role="tablist">
                <button v-for="item in recordTabs" :key="item" role="tab" :aria-selected="recordTab === item" @click="recordTab = item">{{ item }}</button>
              </div>
              <RunTimeline v-show="recordTab === '执行日志'" :events="logEvents" :diagnostic="false" :visible="recordTab === '执行日志'" :run-id="detail.id"/>
              <RunTimeline v-show="recordTab === '诊断日志'" :events="logEvents" diagnostic :visible="recordTab === '诊断日志'" :run-id="detail.id"/>
              <RunFiles v-if="recordTab === '录像与导出'" :run-id="detail.id" :status="detail.status"/>
              <template v-if="recordTab === '执行结果'">
                <RunReport :run-id="detail.id" :result="detail.result || {}" :events="logEvents"/>
                <p v-if="!detail.result" class="helper">任务结束后显示结算和逐项结果。</p>
              </template>
              <RunPerformance v-if="recordTab === '性能'" :run-id="detail.id" :result="detail.result || {}" :events="logEvents" :current="metricsFor(detail.id)"/>
            </div>
          </div>
        </section>

        <footer>Cloud NTE · 私有控制台<span>国服官方云游戏版</span></footer>
      </div>
    </main>
  </div>

  <NModal v-model:show="accountModal" preset="card" :title="accountEdit ? '编辑账号' : '添加账号'" style="width:460px;max-width:94vw">
    <NForm>
      <NFormItem label="账号名称"><NInput v-model:value="accountForm.name" placeholder="例如：主账号" maxlength="80"/></NFormItem>
      <NFormItem label="备注（可选）"><NInput v-model:value="accountForm.note" :maxlength="200" placeholder="例如常用角色或账号用途"/></NFormItem>
      <NFormItem label="登录手机号（可选，自动填入官方登录框）"><NInput v-model:value="accountForm.login_phone" placeholder="11 位手机号" :maxlength="11" :input-props="{ inputmode: 'tel', autocomplete: 'tel' }"/></NFormItem>
      <NFormItem label="启用账号"><NSwitch v-model:value="accountForm.enabled"/></NFormItem>
    </NForm>
    <NButton type="primary" block :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount()">保存账号</NButton>
    <NButton block secondary type="primary" style="margin-top:10px" :loading="busy" :disabled="!accountForm.name.trim()" @click="saveAccount(true)">保存并登录</NButton>
  </NModal>

  <NModal :show="!!quickLauncher" preset="card" :title="`运行任务 · ${quickLauncher?.name || ''}`" style="width:520px;max-width:94vw" @update:show="v => { if (!v) quickLauncher = null }">
    <template v-if="quickLauncher">
      <div class="quick-launcher-section">
        <div class="quick-launcher-head">
          <div>
            <b>按每周计划运行</b>
            <p class="helper" style="margin:2px 0 0">使用已保存为默认的今日时段顺序与长期设置。</p>
          </div>
          <NButton type="primary" secondary @click="openQuickWeek(true)">查看 / 执行今日时段</NButton>
        </div>
      </div>

      <div class="quick-launcher-section">
        <div class="quick-launcher-head" style="margin-bottom:10px">
          <b>单次运行</b>
          <NButton text size="small" type="primary" @click="openQuickWeek(false)">编辑每周计划 →</NButton>
        </div>
        <div class="quick-mode-row">
          <NButton size="small" :type="quickMode === 'stamina' ? 'primary' : 'default'" @click="quickMode = 'stamina'">清体力</NButton>
          <NButton size="small" :type="quickMode === 'bagel' ? 'primary' : 'default'" @click="quickMode = 'bagel'">呗果日常</NButton>
          <NButton size="small" :type="quickMode === 'overworld' ? 'primary' : 'default'" @click="quickMode = 'overworld'">锄大地</NButton>
          <NButton size="small" :type="quickMode === 'overworld_v2' ? 'primary' : 'default'" @click="quickMode = 'overworld_v2'">锄大地 v2（警车版）</NButton>
          <NButton size="small" :type="quickMode === 'mail' ? 'primary' : 'default'" @click="quickMode = 'mail'">仅领邮件</NButton>
          <NButton size="small" secondary @click="compose(quickLauncher.id)">多模块自由组合…</NButton>
        </div>
        <div v-if="quickMode === 'stamina'" class="quick-stamina-box">
          <label>选择已验证副本
            <NSelect :value="quickTargetKey()" :options="verifiedTargetOptions" @update:value="setQuickTargetKey"/>
          </label>
          <div class="quick-inline-grid">
            <label>领奖份数<NInputNumber v-model:value="quickTarget.runs" :min="1" :max="20"/></label>
            <label class="quick-switch"><span>优先双倍领奖</span><NSwitch v-model:value="quickDoubleClaim"/></label>
            <label class="quick-switch"><span>先看培养计划</span><NSwitch v-model:value="quickCultivation"/></label>
          </div>
        </div>
        <p v-else class="helper" style="margin:8px 0 0">使用账号常用默认参数单独执行一次「{{ quickMode === 'bagel' ? '呗果日常' : quickMode === 'overworld' ? '锄大地' : quickMode === 'overworld_v2' ? '锄大地 v2（警车版）' : '领取邮件' }}」。</p>
        <NButton type="primary" block style="margin-top:14px" :loading="busy" @click="runQuickOnce">立即执行本次任务</NButton>
      </div>
    </template>
  </NModal>

  <NModal v-model:show="taskModal" preset="card" :title="quickDaily ? '选择账号运行日常' : developerTask ? '开发与诊断工具' : '选择要运行的任务'" style="width:540px;max-width:94vw">
    <NForm :disabled="busy">
      <NFormItem label="账号"><NSelect v-model:value="selectedAccount" :options="accountOptions" placeholder="选择账号"/></NFormItem>
      <NFormItem v-if="!quickDaily" label="任务"><NSelect :value="selectedTask" :options="taskOptions" @update:value="changeTask"/></NFormItem>
      <p class="helper">{{ quickDaily ? '选择账号后查看今天的时段和模块。' : task?.description }}</p>
      <TaskParameters v-if="!quickDaily && !['daily_routine', 'cloud_management'].includes(selectedTask)" v-model="params" :task="task"/>
      <NAlert v-if="selectedTask === 'browser_probe'" type="warning" style="margin-bottom:16px">探针会进入云游戏并使用时长。输入测试会移动角色，请先将角色置于安全场景。</NAlert>
    </NForm>
    <NButton type="primary" block style="margin-top:20px" :loading="busy" :disabled="!selectedAccount" @click="submitTask">{{ selectedTask === 'daily_routine' ? '选择今天的时段' : '立即运行' }}</NButton>
  </NModal>
  <ScheduleEditor v-if="scheduleModal" :schedule="scheduleEdit" :account-id="scheduleAccount" :accounts="accounts" :tasks="tasks" :busy="busy" @close="scheduleModal = false" @save="saveSchedule"/>
</template>

<style scoped>
.parallel-runs{margin-bottom:20px}.parallel-run{display:flex;align-items:center;gap:18px;padding:14px 0;border-bottom:1px solid var(--border)}.parallel-run>div{flex:1}.parallel-run p{font-size:12px;color:var(--muted);margin-top:4px}.parallel-run>span{font-size:12px;color:var(--text-secondary)}.heading-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.quick-launcher-section{padding:14px;border:1px solid var(--border);border-radius:10px;background:var(--surface-muted);margin-bottom:14px}.quick-launcher-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.quick-mode-row{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}.quick-stamina-box{display:grid;gap:12px;padding:12px;background:var(--surface);border:1px solid var(--border);border-radius:8px}
.quick-stamina-box label{display:grid;gap:6px;font-size:12px;color:var(--text-secondary)}
.quick-inline-grid{display:grid;grid-template-columns:120px 1fr 1fr;gap:12px;align-items:end}
.quick-switch{display:grid;gap:6px;justify-items:start}
@media(max-width:600px){.quick-inline-grid{grid-template-columns:1fr}}
</style>
