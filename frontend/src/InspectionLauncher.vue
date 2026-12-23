<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowLeft, ArrowRight, CircleAlert, LoaderCircle, RefreshCw } from 'lucide-vue-next'
import { api, statusLabels, type Account, type Run, type RunSummary } from './api'
import { consolePath, inspectionLabels, samePlayer, type InspectionStatus } from './inspection'

const accounts = ref<Account[]>([]), runs = ref<RunSummary[]>([])
const requested = new URLSearchParams(location.search).get('account') || ''
const accountId = ref(requested), minutes = ref(30)
const state = ref<InspectionStatus>({ phase: 'idle' })
const busy = ref(false), loaded = ref(false), error = ref('')
const selected = computed(() => accounts.value.find(a => a.id === accountId.value))
const login = computed(() => selected.value?.auth_status !== 'ready' || !selected.value?.expected_uid)
const occupied = computed(() => {
  const selectedAccount = selected.value
  return selectedAccount && runs.value.find(run => samePlayer(selectedAccount, accounts.value.find(a => a.id === run.account_id)))
})
const budget = computed(() => {
  const balance = selected.value?.cloud_balance
  if (balance?.membership_status === 'active') return '最近查询时会员有效'
  return balance?.free_minutes != null ? '最近查询的免费时长为 ' + balance.free_minutes + ' 分钟' : ''
})
let timer = 0, request = 0, mounted = false
function changed() {
  if (typeof BroadcastChannel === 'undefined') return
  const channel = new BroadcastChannel('cloud-nte-inspection')
  channel.postMessage('refresh')
  channel.close()
}
function follow(data: InspectionStatus) {
  const path = consolePath(data)
  if (path) {
    changed()
    location.replace(path)
    return
  }
  state.value = data
  if (data.id) {
    clearTimeout(timer)
    timer = window.setTimeout(refresh, 650)
  }
}
async function refresh() {
  if (!mounted || busy.value) return
  clearTimeout(timer)
  const turn = ++request
  try {
    const data = await api<InspectionStatus>('/inspection')
    if (turn !== request) return
    if (data.id) {
      error.value = ''
      follow(data)
      return
    }
    const [available, active] = await Promise.all([api<Account[]>('/accounts'), api<RunSummary[]>('/runs/active')])
    if (turn !== request) return
    if (state.value.id) changed()
    accounts.value = available
    runs.value = active
    const candidate = available.find(a => a.id === accountId.value)
      || available.find(a => a.id === data.account_id)
      || available.find(a => a.enabled && a.auth_status === 'ready' && a.expected_uid)
      || available.find(a => a.enabled) || available[0]
    accountId.value = candidate?.id || ''
    state.value = data
    loaded.value = true
    error.value = ''
  } catch (e) {
    if (turn === request) error.value = (e as Error).message
  }
}
async function start() {
  if (!selected.value || busy.value || state.value.id || occupied.value) return
  ++request
  busy.value = true
  error.value = ''
  try {
    const account_id = selected.value.id
    if (login.value) {
      const run = await api<Run>('/runs', 'POST', { account_id, task_id: 'login', params: {} })
      location.assign('/#/runs/' + run.id)
      return
    }
    const data = await api<InspectionStatus>('/inspection', 'POST', { account_id, minutes: minutes.value })
    changed()
    if (mounted) follow(data)
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
async function stop() {
  if (!state.value.id || busy.value) return
  ++request
  busy.value = true
  try {
    follow(await api<InspectionStatus>('/inspection/' + state.value.id, 'DELETE'))
    changed()
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
onMounted(() => {
  mounted = true
  document.title = '云诊断台 · 异环'
  void refresh()
  window.addEventListener('focus', refresh)
})
onBeforeUnmount(() => {
  mounted = false
  ++request
  clearTimeout(timer)
  window.removeEventListener('focus', refresh)
})
</script>

<template>
  <main class="launcher">
    <div class="launch-body">
      <a class="back" href="/"><ArrowLeft :size="15"/>工作台</a>
      <section aria-labelledby="launch-title">
        <h1 id="launch-title">云诊断台</h1>
        <p>在同一画面里调试步骤、接管键鼠、录制示范或让 Agent 操作游戏。</p>
        <div v-if="error" class="problem" role="alert">{{ error }}<button @click="refresh"><RefreshCw :size="14"/>刷新</button></div>
        <div v-if="state.id || (!loaded && !error)" class="pending" role="status">
          <LoaderCircle class="spin" :size="17"/>{{ state.id ? inspectionLabels[state.phase] : '正在核对账号' }}
          <button v-if="state.phase === 'starting'" :disabled="busy" @click="stop">取消启动</button>
        </div>
        <template v-else-if="loaded">
          <div v-if="state.phase === 'failed' && state.account_id === accountId" class="problem" role="alert">
            <CircleAlert :size="16"/>{{ state.message }}
          </div>
          <form v-if="accounts.length" @submit.prevent="start">
            <label>游戏账号
              <select v-model="accountId" :disabled="busy" required @change="error = ''">
                <option v-for="a in accounts" :key="a.id" :value="a.id">
                  {{ a.name }} · {{ a.enabled ? statusLabels[a.auth_status] || '待登录' : '已停用' }}
                </option>
              </select>
            </label>
            <template v-if="!selected?.enabled">
              <p>此账号已停用，请在工作台启用或选择其他账号。</p>
              <a class="action" href="/">管理账号<ArrowRight :size="15"/></a>
            </template>
            <template v-else-if="occupied">
              <p>同一游戏账号正在排队或执行任务。结束后可以启动诊断。</p>
              <div class="actions">
                <button type="button" @click="refresh"><RefreshCw :size="14"/>刷新</button>
                <a class="action" :href="'/#/runs/'+occupied.id">查看任务<ArrowRight :size="15"/></a>
              </div>
            </template>
            <template v-else-if="login">
              <p>需要先登录云游戏。完成登录后，从工作台重新打开云诊断台。</p>
              <button class="action" :disabled="busy">登录游戏账号<ArrowRight :size="15"/></button>
            </template>
            <template v-else>
              <label>会话上限
                <select v-model="minutes" :disabled="busy">
                  <option v-for="m in [15,30,60,120,240]" :key="m" :value="m">{{ m < 60 ? m+' 分钟' : (m/60)+' 小时' }}</option>
                </select>
              </label>
              <p class="budget">{{ budget ? budget + '。' : '' }}启动时重新核对余额，仅使用免费或会员时长。</p>
              <div class="launch-end">
                <p>默认仅观看。关掉标签页后会话仍会继续，回到工作台可重新打开或结束诊断。</p>
                <button class="action" :disabled="busy">{{ busy ? '正在启动' : '启动诊断' }}<ArrowRight :size="15"/></button>
              </div>
            </template>
          </form>
          <div v-else class="missing">
            <p>先在工作台添加一个游戏账号并完成登录。</p>
            <a class="action" href="/">前往工作台<ArrowRight :size="15"/></a>
          </div>
        </template>
      </section>
    </div>
  </main>
</template>

<style scoped>
.launcher { display: flex; padding: clamp(28px, 10vh, 110px) 16px 32px; justify-content: center; min-height: 100dvh }
.launch-body { width: min(100%, 484px) }
section { margin-top: 18px; padding: clamp(20px, 4vw, 32px); border: 1px solid var(--border); border-radius: 12px; background: var(--surface); box-shadow: var(--shadow-card) }
h1 { font-size: 23px; line-height: 1.4; margin-bottom: 8px }
p, .back { color: var(--muted); font-size: 14px; line-height: 1.65 }
a, button { color: var(--text-secondary); display: inline-flex; align-items: center; justify-content: center; gap: 6px; font-size: 14px; cursor: pointer; border: 0; background: none; text-decoration: none; white-space: nowrap }
a:hover, button:hover { color: var(--accent) }
form, .missing { display: grid; grid-template-columns: minmax(0, 1fr); gap: 19px; margin-top: 28px }
label { display: grid; font-size: 14px; color: var(--text); gap: 6px; font-weight: 500; min-width: 0 }
select { min-width: 0; width: 100%; background: var(--surface); border: 1px solid var(--border-strong); font: inherit; font-weight: 400; color: var(--text); padding: 0 12px; height: 40px; border-radius: 6px }
.budget { margin-top: -11px; font-size: 13px }
.pending, .problem, .actions { display: flex; align-items: center; gap: 10px; margin-top: 22px; font-size: 14px }
.pending button, .problem button { margin-left: auto }
.actions { justify-content: flex-end; margin: 0 }
.problem { padding: 12px 14px; background: var(--warning-surface); color: var(--warning-text); border-radius: 6px; overflow-wrap: anywhere }
.problem svg { flex-shrink: 0 }
.launch-end { display: grid; gap: 19px; border-top: 1px solid var(--border); padding-top: 16px }
.action { justify-self: end; background: var(--accent); color: white; padding: 9px 16px; border-radius: 6px; font-weight: 500 }
.action:hover { background: var(--accent-hover); color: white }
button:disabled { opacity: .6; cursor: wait }
@media (prefers-reduced-motion: no-preference) {
  section { animation: show .16s ease-out }
  .spin { animation: spin 1.2s linear infinite }
  @keyframes spin { to { transform: rotate(360deg) } }
  @keyframes show { from { opacity: 0; transform: translateY(4px) } }
}
</style>
