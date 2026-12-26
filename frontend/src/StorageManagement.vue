<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NCheckbox, NModal, useMessage } from 'naive-ui'
import { LockKeyhole, RefreshCw } from 'lucide-vue-next'
import { api } from './api'
import {
  bytes, canClear, categories, defaults, estimated, headings, total,
  type Category, type CleanupResult, type StoragePreview, type StorageReport,
} from './storage'

const message = useMessage()
const report = ref<StorageReport>()
const selected = ref<Category[]>([])
const preview = ref<StoragePreview>()
const phase = ref<'idle' | 'loading' | 'preview' | 'cleaning'>('idle')
const error = ref('')
const busy = computed(() => phase.value !== 'idle')
const descriptions = computed(() => ({
  diagnostics: '自动生成的文件和旧日志，保留手动录制与标记保留的素材',
  history: '清除已结束任务的详情和普通日志，保留防重复执行记录',
  downloads: report.value?.managed
    ? '清理 uv 和更新临时文件，缺少的依赖包会按需重新下载'
    : '当前服务没有托管桌面缓存',
}))

async function load() {
  phase.value = 'loading'
  error.value = ''
  try {
    const data = await api<StorageReport>('/system/storage')
    report.value = data
    selected.value = defaults(data)
  } catch (e) {
    error.value = (e as Error).message
    report.value = undefined
  } finally {
    phase.value = 'idle'
  }
}

function toggle(key: Category, checked: boolean) {
  selected.value = checked ? [...selected.value, key] : selected.value.filter(k => k !== key)
}

async function review() {
  if (busy.value || !selected.value.length) return
  phase.value = 'preview'
  try {
    preview.value = await api<StoragePreview>('/system/storage/preview', 'POST', { categories: selected.value })
  } catch (e) {
    message.warning((e as Error).message)
    await load()
  } finally {
    phase.value = 'idle'
  }
}

async function clean() {
  if (busy.value || !preview.value) return
  phase.value = 'cleaning'
  try {
    const result = await api<CleanupResult>('/system/storage/cleanup', 'POST', {
      confirm: true, token: preview.value.token,
    })
    const summary = '已清理 ' + result.removed_files + ' 个文件、' + result.history_count +
      ' 条历史，释放约 ' + bytes(result.released_bytes)
    if (result.compacted === false) message.warning(summary + '。数据库空间暂未完全回收，请稍后重试。')
    else if (result.skipped_files) message.warning(summary + '。已跳过 ' + result.skipped_files + ' 个占用或变动的文件。')
    else message.success(summary)
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    preview.value = undefined
    await load()
  }
}

onMounted(load)
</script>

<template>
  <section class="panel storage" aria-label="存储与缓存管理" :aria-busy="busy">
    <div class="section-title">
      <h2>存储与缓存管理</h2>
      <NButton size="small" :loading="phase === 'loading'" :disabled="busy" @click="load">
        <template #icon><RefreshCw :size="14" /></template>刷新
      </NButton>
    </div>
    <p v-if="error" class="helper" role="alert">{{ error }}</p>
    <template v-else-if="report">
      <p class="overview">数据与可管理缓存共 <strong>{{ bytes(total(report)) }}</strong></p>
      <div class="segments" aria-hidden="true">
        <span v-for="key in categories" :key="key" :class="'meter-' + key" :style="{ flexGrow: report[key].size_bytes }" />
        <span class="meter-protected" :style="{ flexGrow: report.protected.size_bytes }" />
      </div>
      <div v-for="key in categories" :key="key" class="storage-row">
        <NCheckbox
          :disabled="busy || !canClear(report, key) || !!report.busy_reason"
          :checked="selected.includes(key)" :aria-label="headings[key]"
          @update:checked="toggle(key, $event)"
        >
          <strong><i :class="'meter-' + key" />{{ headings[key] }}</strong>
          <small>{{ descriptions[key] }}</small>
        </NCheckbox>
        <b>{{ key === 'history' ? '约 ' : '' }}{{ bytes(report[key].size_bytes) }}</b>
      </div>
      <div class="storage-row safe">
        <LockKeyhole :size="16" aria-hidden="true" />
        <div>
          <strong><i class="meter-protected" />受保护数据 · 不会清理</strong>
          <small>账号登录状态、排班、密钥及其他保留文件</small>
        </div>
        <b>{{ bytes(report.protected.size_bytes) }}</b>
      </div>
      <div class="storage-actions">
        <div aria-live="polite">
          <span v-if="report.busy_reason">{{ report.busy_reason }}空闲后请刷新。</span>
          <template v-else>
            预计释放 <strong>{{ bytes(estimated(report, selected)) }}</strong>
            <small>数据库压缩和共享文件会影响实际释放空间。</small>
          </template>
        </div>
        <NButton
          type="primary" :disabled="busy || !selected.length || !!report.busy_reason"
          :loading="phase === 'preview'" @click="review"
        >预览清理</NButton>
      </div>
    </template>
    <p v-else class="helper" role="status">正在统计文件与运行记录…</p>
  </section>
  <NModal :show="!!preview" preset="card" title="确认清理所选内容？"
    style="width:min(440px, calc(100vw - 32px))" :closable="!busy" :mask-closable="!busy"
    :close-on-esc="!busy" @update:show="!$event && !busy && (preview = undefined)">
    <template v-if="preview">
      <strong>预计释放 {{ bytes(preview.estimated_bytes) }}</strong>
      <p>{{ preview.categories.map(key => headings[key]).join('、') }}</p>
      <p>将清理 {{ preview.files }} 个文件<span v-if="preview.categories.includes('history')">和 {{ preview.history_count }} 条历史详情，并压缩数据库</span>。此操作无法撤销。</p>
      <p class="helper">账号、登录状态、排班和密钥都会保留。</p>
      <div class="storage-actions">
        <NButton :disabled="busy" @click="preview = undefined">取消</NButton>
        <NButton type="error" :loading="phase === 'cleaning'" @click="clean">确认清理</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.storage .section-title { margin-bottom: 8px; }
.overview { color: var(--text-secondary); margin: 0; }
.overview strong, .storage-actions strong { color: var(--accent); font-variant-numeric: tabular-nums; }
.segments { display: flex; height: 8px; margin: 12px 0; border-radius: 6px; overflow: hidden; background: var(--surface-muted); }
.meter-diagnostics { background: var(--accent); }
.meter-history { background: #d59418; }
.meter-downloads { background: #11927b; }
.meter-protected { background: #94a3b8; }
.storage-row, .storage-actions { display: flex; align-items: center; gap: 10px; justify-content: space-between; }
.storage-row { padding: 12px 0; border-bottom: 1px solid var(--border); }
.storage-row b { font-variant-numeric: tabular-nums; font-size: 14px; white-space: nowrap; }
.storage-row strong { display: inline-flex; align-items: center; gap: 7px; color: var(--text-secondary); font-size: 14px; }
.storage-row i { width: 8px; height: 8px; border-radius: 50%; }
.storage-row small, .storage-actions small { display: block; font-size: 12px; line-height: 1.6; color: var(--muted); }
.safe { color: var(--muted); }
.safe div { flex: 1; }
.storage-actions { flex-wrap: wrap; padding-top: 16px; }
@media (max-width: 540px) {
  .storage-row { align-items: flex-start; gap: 7px; }
  .storage-row strong { font-size: 13px; }
  .storage-row b { font-size: 12px; padding-top: 3px; }
  .storage-actions :deep(.n-button) { flex: 1; }
}
</style>
