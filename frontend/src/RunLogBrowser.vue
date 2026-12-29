<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NInput, NSelect } from 'naive-ui'
import { readApi, apiPath, type RunEvent } from './api'
import RunTimeline from './RunTimeline.vue'
import type { components } from './generated/api'

const props = defineProps<{ runId: string; channel: 'execution' | 'diagnostic'; active: boolean }>()
const emit = defineEmits<{ phase: [message: string] }>()
const pageSize = 100
const entries = ref<RunEvent[]>([])
const anchors = ref<(number | null)[]>([null])
const next = ref<number | null>(null)
const level = ref<string | null>(null)
const levels = [
  { label: '错误', value: 'error' }, { label: '警告', value: 'warning' },
  { label: '信息', value: 'info' }, { label: '调试', value: 'debug' },
]
const text = ref(''), keyword = ref(''), error = ref('')
const loading = ref(false), expired = ref(false), following = ref(true), newLogs = ref(false)
const latest = computed(() => anchors.value.length === 1)
let request = 0, stream: EventSource | null = null, timer: ReturnType<typeof setTimeout> | undefined
let reading: AbortController | undefined
const streamError = ref('')

function stopStream() {
  reading?.abort()
  reading = undefined
  stream?.close()
  stream = null
  streamError.value = ''
  clearTimeout(timer)
  timer = undefined
}

async function load() {
  const current = ++request
  stopStream()
  loading.value = true
  error.value = ''
  newLogs.value = false
  const filter = new URLSearchParams({ channel: props.channel })
  if (level.value) filter.set('level', level.value)
  if (keyword.value) filter.set('q', keyword.value)
  const paging = new URLSearchParams(filter)
  const cursor = anchors.value.at(-1)
  if (cursor !== null && cursor !== undefined) paging.set('before', String(cursor))
  const path = `/runs/${props.runId}`
  try {
    reading = new AbortController()
    const page = await readApi<components['schemas']['EventPage']>(`${path}/event-page?${paging}`, reading)
    if (current !== request) return
    entries.value = page.items
    next.value = page.next_before
    expired.value = page.expired ?? false
    if (!latest.value || !props.active || expired.value) return
    filter.set('after', String(page.head_id))
    stream = new EventSource(apiPath(`${path}/stream?${filter}`))
    stream.onopen = () => { if (current === request) streamError.value = '' }
    stream.onerror = () => {
      if (current !== request || !stream) return
      streamError.value = stream.readyState === EventSource.CLOSED
        ? '实时日志连接已断开' : '实时日志连接中断，正在重连'
    }
    let pending: RunEvent[] = []
    let lastId = page.head_id
    stream.addEventListener('log', raw => {
      if (current !== request) return
      const event = JSON.parse((raw as MessageEvent).data) as RunEvent
      if (event.id <= lastId) return
      lastId = event.id
      if (!following.value) { newLogs.value = true; return }
      pending.push(event)
      if (pending.length > pageSize) pending.shift()
      if (timer !== undefined) return
      timer = setTimeout(() => {
        timer = undefined
        if (current !== request) return
        if (!following.value) { newLogs.value = true; pending = []; return }
        const combined = [...entries.value, ...pending]
        entries.value = combined.slice(-pageSize)
        if (combined.length > pageSize || next.value !== null) next.value = entries.value[0]?.id ?? null
        pending = []
      }, 120)
    })
  } catch (e) {
    if (current === request) error.value = (e as Error).message
  } finally {
    if (current === request) { loading.value = false; reading = undefined }
  }
}

function newest() {
  anchors.value = [null]
  following.value = true
  void load()
}
function older() {
  if (next.value === null) return
  anchors.value.push(next.value)
  void load()
}
function newer() {
  anchors.value.pop()
  if (latest.value) following.value = true
  void load()
}
function follow(changed: boolean) {
  following.value = changed
  if (changed && newLogs.value) newest()
}

watch([() => props.runId, () => props.channel, level, keyword], newest, { immediate: true })
watch(() => props.active, () => {
  stopStream()
  if (latest.value && following.value) void load()
  else if (latest.value) newLogs.value = true
})
watch(entries, events => {
  if (props.active && props.channel === 'execution' && latest.value && !level.value && !keyword.value) {
    const milestone = [...events].reverse().find(event => !!event.details.task_phase)
    emit('phase', milestone?.message || events.at(-1)?.message || '')
  }
})
onBeforeUnmount(() => { ++request; stopStream() })
</script>

<template>
  <div class="log-controls">
    <NSelect v-model:value="level" clearable :options="levels" placeholder="全部级别" aria-label="日志级别" style="max-width:160px"/>
    <NInput v-model:value="text" clearable :maxlength="160" placeholder="搜索日志关键词" aria-label="搜索日志关键词"
            @clear="keyword = ''" @keyup.enter="keyword = text.trim()"/>
    <NButton @click="keyword = text.trim()">搜索</NButton>
  </div>
  <NAlert v-if="streamError" type="warning">{{ streamError }} <NButton text @click="load">重新读取</NButton></NAlert>
  <NAlert v-if="error" type="error">{{ error }} <NButton text @click="load">重试</NButton></NAlert>
  <NEmpty v-else-if="expired" description="详细日志已超过保留期"/>
  <NEmpty v-else-if="loading && !entries.length" description="正在读取日志…"/>
  <NEmpty v-else-if="!entries.length" description="当前筛选下没有日志"/>
  <RunTimeline v-else :key="`${channel}:${anchors.at(-1)}`" :events="entries" :diagnostic="channel === 'diagnostic'"
               visible :run-id="runId" @following="follow"/>
  <div v-if="!expired" class="log-pager">
    <span>第 {{ anchors.length }} 页 · {{ entries.length }} 条</span>
    <NButton size="small" :disabled="loading || next === null" @click="older">更早</NButton>
    <NButton size="small" :disabled="loading || latest" @click="newer">更新</NButton>
    <NButton v-if="!latest || newLogs" size="small" secondary @click="newest">回到最新</NButton>
  </div>
</template>

<style scoped>
.log-controls,.log-pager{display:flex;gap:8px;align-items:center;margin:12px 0}
.log-pager{flex-wrap:wrap;color:var(--muted);font-size:12px}
.log-pager span{margin-right:auto}
</style>
