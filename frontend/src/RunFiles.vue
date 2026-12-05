<script setup lang="ts">
import { ref, watch } from 'vue'
import { api, apiPath, timeLabel } from './api'
import type { components } from './generated/api'

type Files = components['schemas']['RunFiles']
const props = defineProps<{ runId: string; status: string }>()
const files = ref<Files>()
const error = ref('')
const refresh = ref(0)
const kinds = ['recording', 'logs'] as const
const names = { recording: '游戏录像', logs: '诊断日志' }
const states: Record<Files['recording'], string> = {
  available: '可以下载', pending: '任务结束后可下载', disabled: '本次任务未开启保存',
  expired: '已超过保留期', no_stream: '本次任务没有可录制的游戏画面', unavailable: '没有生成可下载的文件',
}

watch(() => [props.runId, props.status, refresh.value], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  files.value = undefined
  error.value = ''
  try {
    const data = await api<Files>(`/runs/${props.runId}/files`)
    if (current) files.value = data
  } catch (reason) {
    if (current) error.value = (reason as Error).message
  }
}, { immediate: true })

function size(bytes: number) {
  return bytes < 1048576 ? `${Math.ceil(bytes / 1024)} KB` : `${(bytes / 1048576).toFixed(1)} MB`
}
function deadline(meta: Files, kind: typeof kinds[number]) {
  const expires = kind === 'recording' ? meta.recording_expires_at : meta.expires_at
  const days = kind === 'recording' ? meta.recording_retention_days : meta.retention_days
  return expires ? '可下载至 ' + timeLabel(expires) : `从任务结束起保留 ${days} 天`
}
</script>

<template>
  <section class="run-files" aria-label="录像与导出">
    <div v-if="error" role="alert">{{ error }} <button type="button" @click="refresh++">重新加载</button></div>
    <p v-else-if="!files" role="status">正在读取文件状态…</p>
    <template v-else>
      <div v-for="kind in kinds" :key="kind" class="file-row">
        <div>
          <strong>{{ names[kind] }}</strong>
          <span>{{ kind === 'recording' ? 'WebM' : 'JSONL · UTF-8' }}<template v-if="kind === 'recording' && files.recording_bytes"> · {{ size(files.recording_bytes) }}</template></span>
          <span v-if="['available', 'pending'].includes(files[kind])">{{ deadline(files, kind) }}</span>
        </div>
        <a v-if="files[kind] === 'available'" :href="apiPath(`/runs/${runId}/files/${kind}`)" download>
          {{ kind === 'recording' ? '下载录像' : '导出日志' }}
        </a>
        <span v-else>{{ states[files[kind]] }}</span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.file-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 16px 0; border-bottom: 1px solid var(--border); }
.file-row > div { display: grid; gap: 4px; }
.file-row span, .run-files p { color: var(--muted); font-size: 13px; }
.file-row a { color: var(--accent); font-weight: 600; }
</style>
