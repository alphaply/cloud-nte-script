<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowLeft, ArrowRight, ChevronDown, CircleAlert, CircleCheck, Clock3, Eye, Infinity as Unlimited, LoaderCircle, Power, RefreshCw, Scan, UserRound } from 'lucide-vue-next'
import { api, statusLabels, timeLabel, type Account, type Run, type RunSummary } from './api'
import { cloudDuration, passLabel } from './accountBalance'
import { consolePath, inspectionLabels, samePlayer, type InspectionStatus } from './inspection'
import AgentProfiles from './console/AgentProfiles.vue'

const savingModel = ref(false)
function profileRequest<T = boolean>(type: string, fields: Record<string, unknown> = {}) {
  return api<T>('/inspection/profiles', 'POST', { ...fields, type })
}

const accounts = ref<Account[]>([]), runs = ref<RunSummary[]>([])
const requested = new URLSearchParams(location.search).get('account') || ''
const durations = [null, 15, 30, 60, 120, 240]
const accountId = ref(requested), minutes = ref<number | null>(null)
const state = ref<InspectionStatus>({ phase: 'idle' })
const busy = ref(false), loaded = ref(false), error = ref('')
const selected = computed(() => accounts.value.find(a => a.id === accountId.value))
const login = computed(() => selected.value?.auth_status !== 'ready' || !selected.value?.expected_uid)
const occupied = computed(() => {
  const selectedAccount = selected.value
  return selectedAccount && runs.value.find(run => samePlayer(selectedAccount, accounts.value.find(a => a.id === run.account_id)))
})
const balance = computed(() => selected.value?.cloud_balance)
const available = computed(() => selected.value?.enabled && !login.value && !occupied.value)
const timerHint = computed(() => {
  const b = balance.value
  if (b?.free_minutes != null && !(b.membership_days && b.membership_days > 0)) {
    const safe = Math.max(0, b.free_minutes - 2)
    if (!safe) return '上次查询时免费时长不足，启动时会重新核对。'
    if (!minutes.value || minutes.value > safe) return '按上次余额预计可用 ' + safe + ' 分钟，已预留 2 分钟退出。'
  }
  return minutes.value === null ? '手动结束会话，仍受可用云时长限制。' : '到时自动退出游戏，也可提前结束。'
})
function durationLabel(m: number | null) {
  return m === null ? '不限时' : m < 60 ? m + ' 分钟' : m / 60 + ' 小时'
}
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
  if (!selected.value?.enabled || busy.value || savingModel.value || state.value.id || occupied.value) return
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
      <nav aria-label="导航">
        <a href="/"><ArrowLeft :size="16"/>返回工作台</a>
        <button v-if="loaded && !state.id" type="button" :disabled="busy" @click="refresh">
          <RefreshCw :size="14"/>刷新账号
        </button>
      </nav>
      <section aria-labelledby="launch-title">
        <div class="settings">
          <header>
            <h1 id="launch-title"><Scan :size="25" aria-hidden="true"/>云诊断台</h1>
            <p>调试步骤、录制示范或让 Agent 操作游戏。</p>
          </header>
          <div v-if="error" class="problem" role="alert">
            <CircleAlert :size="16"/><span>{{ error }}</span>
            <button type="button" @click="refresh">重试</button>
          </div>
          <div v-if="state.id || (!loaded && !error)" class="pending" role="status">
            <LoaderCircle class="spin" :size="18"/>{{ state.id ? inspectionLabels[state.phase] : '正在核对账号' }}
            <button v-if="state.phase === 'starting'" :disabled="busy" @click="stop">取消启动</button>
          </div>
          <template v-else-if="loaded">
            <div v-if="state.phase === 'failed' && state.account_id === accountId" class="problem" role="alert">
              <CircleAlert :size="16"/><span>{{ state.message }}</span>
            </div>
            <form v-if="accounts.length" @submit.prevent="start">
              <div>
                <div class="label-line">
                  <label for="game-account">游戏账号</label>
                  <span v-if="available" class="ready"><CircleCheck :size="14"/>已登录</span>
                  <span v-else>{{ !selected?.enabled ? '已停用' : occupied ? '任务进行中' : '需登录' }}</span>
                </div>
                <div class="account">
                  <UserRound :size="17"/>
                  <select id="game-account" v-model="accountId" :disabled="busy" required @change="error = ''">
                    <option v-for="a in accounts" :key="a.id" :value="a.id">
                      {{ a.name }}{{ a.enabled && a.auth_status === 'ready' && a.expected_uid ? '' : ' · ' + (a.enabled ? statusLabels[a.auth_status] || '待登录' : '已停用') }}
                    </option>
                  </select>
                  <ChevronDown :size="17"/>
                </div>
              </div>
              <template v-if="!selected?.enabled">
                <p>此账号已停用，请在工作台启用或选择其他账号。</p>
                <a class="action" href="/">管理账号<ArrowRight :size="16"/></a>
              </template>
              <template v-else-if="occupied">
                <p>此账号正在排队或执行任务，结束后即可启动诊断。</p>
                <a class="action" :href="'/#/runs/' + occupied.id">查看任务<ArrowRight :size="16"/></a>
              </template>
              <template v-else-if="login">
                <p>请先登录云游戏，完成后从工作台重新打开云诊断台。</p>
                <button class="action" :disabled="busy">登录游戏账号<ArrowRight :size="16"/></button>
              </template>
              <template v-else>
                <fieldset :disabled="busy" aria-describedby="timer-hint">
                  <legend>会话时长</legend>
                  <div class="durations">
                    <label v-for="m in durations" :key="m ?? 'unlimited'" :class="{chosen: minutes === m}">
                      <input v-model="minutes" type="radio" name="minutes" :value="m"/>
                      <Unlimited v-if="m === null" :size="17" aria-hidden="true"/>{{ durationLabel(m) }}
                    </label>
                  </div>
                  <p id="timer-hint" aria-live="polite">{{ timerHint }}</p>
                </fieldset>
                <button class="action" :disabled="busy || savingModel">
                  <LoaderCircle v-if="busy" class="spin" :size="16"/>{{ busy ? '正在启动' : '启动诊断' }}<ArrowRight v-if="!busy" :size="16"/>
                </button>
              </template>
            </form>
            <div v-else class="missing">
              <p>在工作台添加游戏账号并登录，即可开始诊断。</p>
              <a class="action" href="/">前往工作台<ArrowRight :size="16"/></a>
            </div>
            <details class="profile-setup profile-fold">
              <summary>高级：预先配置游戏 Agent 模型（可选）</summary>
              <div class="profile-fold-body">
                <AgentProfiles :launcher="profileRequest" :disabled="busy" @saving="savingModel = $event"/>
              </div>
            </details>
          </template>
        </div>
        <aside aria-label="会话说明">
          <div v-if="selected && !state.id" class="balance">
            <h2><Clock3 :size="17"/>云游戏时长</h2>
            <dl>
              <div><dt>畅玩卡</dt><dd>{{ passLabel(balance) }}</dd></div>
              <div><dt>免费时长</dt><dd>{{ cloudDuration(balance?.free_minutes) }}</dd></div>
            </dl>
            <p v-if="balance?.observed_at">上次查询 {{ timeLabel(balance.observed_at) }}</p>
            <p>连接时核对余额，仅用会员或免费时长。</p>
          </div>
          <div>
            <h2><Eye :size="17"/>默认仅观看</h2>
            <p>接管后按 <kbd>F8</kbd> 急停并交还键鼠。</p>
          </div>
          <div>
            <h2><Power :size="17"/>结束诊断</h2>
            <p>关闭标签页后会话仍会继续。<br/>可从工作台重新打开或结束。</p>
          </div>
        </aside>
      </section>
    </div>
  </main>
</template>

<style scoped>
.launcher {
  display: grid; grid-template-columns: minmax(0, 1fr); place-items: center; margin: 0;
  min-height: 100dvh; padding: 32px 24px max(32px, 10vh);
  --tint: light-dark(var(--accent), #b9d9ff);
}
.launch-body { width: min(100%, 888px); min-width: 0 }
nav, .label-line, dl div, h1, h2, button, a, .pending, .problem, .durations label, .label-line span {
  display: flex; align-items: center; gap: 8px;
}
nav, .label-line, dl div { justify-content: space-between }
nav { margin-bottom: 14px }
a, button {
  font: inherit; color: var(--muted); font-size: 13px; border: 0; padding: 4px 0; background: none;
  cursor: pointer; text-decoration: none; white-space: nowrap; justify-content: center;
}
a:hover, button:hover { color: var(--tint) }
section {
  display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(272px, 1fr);
  overflow: hidden; background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
  box-shadow: var(--shadow-card), 0 12px 40px #10182b06;
}
.settings { padding: clamp(26px, 3.6vw, 44px); min-width: 0 }
.profile-setup {
  margin-top: 20px; --panel: var(--surface); --ink: var(--text); --edge: var(--border);
  --raised: var(--surface); --line: var(--border-strong); --hover: var(--surface-hover);
  --warn: var(--warning-text); --danger: light-dark(#b32624, #ffabab);
}
.profile-fold {
  border: 1px solid var(--border); border-radius: 10px; background: var(--surface-muted);
  overflow: hidden;
}
.profile-fold > summary {
  cursor: pointer; padding: 11px 14px; font-size: 13px; font-weight: 550; color: var(--muted);
  list-style-position: inside;
}
.profile-fold > summary:hover { color: var(--text) }
.profile-fold-body { padding: 4px 14px 14px }
.profile-setup :deep(.row), .profile-setup :deep(button) { display: flex; gap: 8px; align-items: center }
.profile-setup :deep(.flex), .profile-setup :deep(.spacer) { flex: 1; min-width: 0 }
.profile-setup :deep(button), .profile-setup :deep(input), .profile-setup :deep(select) {
  border-radius: 8px; border: 1px solid var(--border-strong); padding: 0 10px;
  background: var(--surface); font: inherit; font-size: 13px; color: var(--text);
  min-width: 0; height: 36px;
}
.profile-setup :deep(.model-choice) { position: relative; display: flex; align-items: center }
.profile-setup :deep(.profiles + .profiles) { margin-top: 8px }
.profile-setup :deep(.profiles select) { height: 40px; width: 100%; font-size: 14px; text-overflow: ellipsis }
.profile-setup :deep(.profiles button) { height: 40px }
@media (max-width: 480px) {
  .profile-setup :deep(.profiles button:not(.planner-toggle) svg) { display: none }
  .profile-setup :deep(.profiles button) { padding: 0 7px }
  .profile-setup :deep(.profiles select) { padding: 0 5px }
}
.profile-setup :deep(button), .profile-setup :deep(select) { cursor: pointer; white-space: nowrap }
.profile-setup :deep(button:hover) { background: var(--surface-hover) }
.profile-setup :deep(button:disabled) { opacity: .6; cursor: default }
.profile-setup :deep(.primary) { background: var(--accent); color: white }
.profile-setup :deep(.primary:hover) { background: var(--accent-hover) }
.profile-setup :deep(.quiet) { border-color: transparent }
.profile-setup :deep(.error), .profile-setup :deep(.remove) { color: var(--danger) }
.profile-setup :deep(.warning) { color: var(--warn) }
.profile-setup :deep(.trust input) { height: 14px }
.profile-setup :deep(.icon) { justify-content: center; padding: 0; width: 30px; height: 30px }
.profile-setup :deep(.model-input input) { padding-right: 36px }
.profile-setup :deep(.model-menu li) { cursor: pointer }
.profile-setup :deep(dialog small) { color: var(--muted) }
.profile-setup :deep(dialog small.error) { color: var(--danger) }
h1 { font-size: 25px; line-height: 1.3; font-weight: 650; gap: 12px; margin-bottom: 9px; color: var(--text) }
h1 svg, .spin { color: var(--tint) }
p { margin: 0; font-size: 14px; color: var(--muted); line-height: 1.65; text-wrap: pretty }
form, .missing { display: grid; grid-template-columns: minmax(0, 1fr); gap: 25px; margin-top: 30px }
.label-line, legend { font-size: 14px; font-weight: 600; margin-bottom: 9px; color: var(--text) }
.label-line span { color: var(--muted); font-weight: 400; gap: 5px; font-size: 13px }
.label-line .ready { color: light-dark(#16734d, #7cdbad) }
.account { display: flex; align-items: center; position: relative; color: var(--muted) }
.account svg { position: absolute; left: 14px; pointer-events: none }
.account svg:last-child { left: auto; right: 14px }
select, .durations label {
  border-radius: 8px; border: 1px solid var(--border-strong); font: inherit; font-size: 14px;
  color: var(--text-secondary); cursor: pointer; background: var(--surface); min-width: 0;
}
select { width: 100%; padding: 0 40px; height: 44px; appearance: none; text-overflow: ellipsis; color: var(--text) }
fieldset, legend { border: 0; padding: 0; margin-inline: 0; min-width: 0 }
.durations { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 8px }
.durations label { height: 40px; justify-content: center; position: relative; gap: 6px; white-space: nowrap; border-color: var(--border) }
.durations input { appearance: none; opacity: 0; position: absolute; margin: 0; inset: 0; width: 100%; height: 100%; cursor: pointer }
select:hover, .durations label:hover { border-color: var(--accent-border); background: var(--surface-hover) }
.durations label.chosen { color: var(--tint); font-weight: 600; background: var(--accent-soft); border-color: var(--tint); box-shadow: inset 0 0 0 .5px var(--tint) }
select:focus-visible, .durations label:has(:focus-visible), a:focus-visible { outline: 3px solid var(--accent-focus-ring); outline-offset: 2px }
#timer-hint { margin-top: 10px; font-size: 13px }
.action { border-radius: 8px; background: var(--accent); color: white; font-size: 15px; font-weight: 550; min-height: 44px; gap: 9px }
.action:hover { color: white; background: var(--accent-hover) }
.action .spin { color: inherit }
button:disabled, select:disabled, fieldset:disabled { opacity: .65; cursor: wait }
.pending, .problem { font-size: 14px; margin-top: 26px; color: var(--muted); min-height: 38px }
.pending button, .problem button { margin-left: auto; color: inherit; text-decoration: underline }
.problem { background: var(--warning-surface); color: var(--warning-text); padding: 12px 14px; border-radius: 8px; overflow-wrap: anywhere }
.problem svg { flex-shrink: 0 }
aside {
  background: var(--surface-muted); border-left: 1px solid var(--border); padding: 36px 32px;
  display: flex; flex-direction: column; justify-content: center; gap: 24px; min-width: 0;
}
h2 { margin: 0 0 8px; font-size: 14px; font-weight: 600; color: var(--text) }
h2 svg { color: var(--text-secondary) }
aside p, dl { font-size: 13px; color: var(--muted) }
aside p + p { margin-top: 4px }
.balance { border-bottom: 1px solid var(--border); padding-bottom: 22px }
dl { margin: 14px 0 10px; display: grid; gap: 7px }
dd { font-weight: 550; color: var(--text); margin: 0; font-variant-numeric: tabular-nums }
kbd { font: 12px ui-monospace,monospace; padding: 1px 4px; color: var(--text-secondary); background: var(--surface); border: 1px solid var(--border-strong); border-bottom-width: 2px; border-radius: 4px }
@media (max-width: 720px) {
  .launcher { padding: 18px 14px 32px; align-items: start }
  .launch-body { max-width: 520px }
  section { grid-template-columns: minmax(0,1fr) }
  .settings, aside { padding: 24px 20px }
  aside { gap: 18px; border-top: 1px solid var(--border); border-left: 0 }
  form, .missing { gap: 21px; margin-top: 24px }
  h1 { font-size: 22px }
  .balance { padding-bottom: 16px }
  .durations label { font-size: 13px; gap: 3px; height: 42px }
  nav { margin-bottom: 10px }
}
@media (prefers-reduced-motion: no-preference) {
  section { animation: show .17s ease-out }
  button, a, .durations label, select { transition: background-color .14s, border-color .14s, color .14s }
  .spin { animation: spin 1.2s linear infinite }
  @keyframes spin { to { transform: rotate(360deg) } }
  @keyframes show { from { opacity: 0; transform: translateY(4px) } }
}
</style>
