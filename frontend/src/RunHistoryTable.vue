<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NDatePicker, NEmpty, NSelect, NTag } from 'naive-ui'
import { api, statusLabels, timeLabel, type Account, type RunPage, type RunSummary, type Task } from './api'
import { durationLabel } from './runPresentation'

const props = defineProps<{
  accounts: Account[]; tasks: Task[]; overview: boolean; recent: RunSummary[]; busy: boolean; revision: number
}>()
const emit = defineEmits<{ all: []; open: [RunSummary]; remove: [RunSummary] }>()
const rows = ref<RunSummary[]>([]), anchors = ref<(string | null)[]>([null]), next = ref<string | null>(null)
const account = ref<string | null>(null), task = ref<string | null>(null), status = ref<string | null>(null)
const range = ref<[number, number] | null>(null)
const loading = ref(false), error = ref('')
const shown = computed(() => props.overview ? props.recent : rows.value)
const statusOptions = ['queued', 'running', 'succeeded', 'partial', 'skipped', 'failed', 'waiting_login', 'interrupted', 'cancelled']
  .map(value => ({ label: statusLabels[value]!, value }))
const accountOptions = computed(() => props.accounts.map(entry => ({ label: entry.name, value: entry.id })))
const taskOptions = computed(() => props.tasks.map(entry => ({ label: entry.name, value: entry.id })))
let request = 0

async function load() {
  const version = ++request
  if (props.overview) return
  loading.value = true
  error.value = ''
  const query = new URLSearchParams()
  const before = anchors.value.at(-1)
  if (before) query.set('before', before)
  if (account.value) query.set('account_id', account.value)
  if (task.value) query.set('task_id', task.value)
  if (status.value) query.set('status', status.value)
  if (range.value) {
    const end = new Date(range.value[1])
    end.setHours(0, 0, 0, 0)
    end.setDate(end.getDate() + 1)
    query.set('start', String(range.value[0] / 1000))
    query.set('end', String(end.getTime() / 1000))
  }
  try {
    const response = await api<RunPage>(`/runs/history?${query}`)
    if (version !== request) return
    rows.value = response.items
    next.value = response.next_before
  } catch (e) {
    if (version === request) error.value = (e as Error).message
  } finally {
    if (version === request) loading.value = false
  }
}
function older() { if (next.value) { anchors.value.push(next.value); void load() } }
function newer() { if (anchors.value.length > 1) { anchors.value.pop(); void load() } }
function taskName(run: RunSummary) { return run.plan_name || props.tasks.find(entry => entry.id === run.task_id)?.name || run.task_id }
function statusType(value: string) {
  if (value === 'succeeded') return 'success'
  if (value === 'failed') return 'error'
  if (value === 'running' || value === 'queued') return 'info'
  if (['waiting_login', 'partial', 'interrupted'].includes(value)) return 'warning'
  return 'default'
}
function elapsed(run: RunSummary) {
  return run.started_at == null || run.finished_at == null ? null : run.finished_at - run.started_at
}
watch([account, task, status, range, () => props.overview], () => { anchors.value = [null]; void load() }, { immediate: true })
watch(() => props.revision, () => { void load() })
onBeforeUnmount(() => { ++request })
</script>

<template>
  <section class="panel history">
    <div class="section-title">
      <h2>{{ overview ? '最近运行' : '全部任务与日志' }}</h2>
      <NButton v-if="overview" text @click="emit('all')">查看全部 →</NButton>
    </div>
    <div v-if="!overview" class="history-filters">
      <NSelect v-if="accounts.length > 1" v-model:value="account" clearable :options="accountOptions" placeholder="全部账号" aria-label="筛选账号"/>
      <NSelect v-model:value="task" clearable filterable :options="taskOptions" placeholder="全部任务" aria-label="筛选任务"/>
      <NSelect v-model:value="status" clearable :options="statusOptions" placeholder="全部状态" aria-label="筛选状态"/>
      <NDatePicker v-model:value="range" type="daterange" clearable start-placeholder="开始日期" end-placeholder="结束日期"/>
    </div>
    <NAlert v-if="error && !overview" type="error">{{ error }} <NButton text @click="load">重试</NButton></NAlert>
    <NEmpty v-else-if="!shown.length" :description="loading ? '正在读取执行记录…' : '当前筛选下没有执行记录'" style="padding:32px"/>
    <div v-else class="table-wrap">
      <table>
        <thead><tr><th>任务名称</th><th>账号</th><th>状态</th><th>开始／结束</th><th>耗时</th><th v-if="!overview">结果保留至</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="run in shown" :key="run.id">
            <td><b>{{ taskName(run) }}</b><small>{{ run.source === 'schedule' ? '定时触发' : run.source === 'retry' ? '手动重试' : '手动触发' }}</small></td>
            <td>{{ accounts.find(entry => entry.id === run.account_id)?.name || '账号' }}</td>
            <td><NTag :type="statusType(run.status)" size="small" :bordered="false">{{ statusLabels[run.status] || run.status }}</NTag></td>
            <td>{{ run.started_at ? timeLabel(run.started_at) : '入队 ' + timeLabel(run.created_at) }}<small v-if="run.finished_at">{{ timeLabel(run.finished_at) }}</small></td>
            <td>{{ durationLabel(elapsed(run)) }}</td>
            <td v-if="!overview">{{ timeLabel(run.result_expires_at) }}</td>
            <td class="history-actions">
              <NButton text type="primary" @click="emit('open', run)">详情</NButton>
              <NButton v-if="run.status === 'queued'" text type="error" :disabled="busy" @click="emit('remove', run)">删除</NButton>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="!overview" class="history-pager">
      <span>第 {{ anchors.length }} 页 · {{ rows.length }} 条</span>
      <NButton size="small" :disabled="loading || anchors.length === 1" @click="newer">上一页</NButton>
      <NButton size="small" :disabled="loading || !next" @click="older">下一页</NButton>
    </div>
  </section>
</template>

<style scoped>
.history-filters{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}
.history-filters :deep(.n-select){width:145px}
.history-actions{white-space:nowrap}.history-actions .n-button+.n-button{margin-left:10px}
.history-pager{display:flex;align-items:center;gap:8px;margin-top:12px;color:var(--muted);font-size:12px}
.history-pager span{margin-right:auto}
</style>
