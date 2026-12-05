<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { NButton } from 'naive-ui'
import { apiPath, type RunEvent } from './api'
import { diagnosticEvent, eventContext, eventHeadline, isBlankEvent } from './runPresentation'
import EventFields from './EventFields.vue'

const props = defineProps<{ events: RunEvent[]; diagnostic: boolean; visible: boolean; runId?: string }>()
const emit = defineEmits<{ following: [following: boolean] }>()
const entries = computed(() =>
  props.events.filter(e => !isBlankEvent(e) && diagnosticEvent(e) === props.diagnostic)
)
const list = ref<HTMLElement>()
const following = ref(true)
watch(following, value => emit('following', value))
const expanded = ref(new Set<number>())
watch(() => props.runId, () => expanded.value.clear())

function toggleDetails(id: number, event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) expanded.value.add(id)
  else expanded.value.delete(id)
}

const HIDDEN_DETAIL_KEYS = new Set([
  'event_id',
  'account_uid',
  'module_id',
  'recorded_at',
  'template_png',
  'message',
  'region',
  'task_phase',
  'screenshot',
  'recovery_screenshot',
  'entry_evidence',
])

const SCREENSHOT_FIELDS: ReadonlyArray<[string, string]> = [
  ['screenshot', '报错现场截图'],
  ['recovery_screenshot', '恢复主界面失败截图'],
  ['entry_evidence', '入场现场截图'],
]

function phaseBadge(event: RunEvent): string | null {
  const tp = event.details?.task_phase as Record<string, any> | undefined
  if (!tp || typeof tp !== 'object') return null
  if (tp.index != null && tp.total != null) return `步骤 ${tp.index}/${tp.total}`
  if (tp.phase === 'recovering') return '恢复主界面'
  if (tp.phase === 'recovered') return '已恢复'
  return null
}

function visibleDetails(event: RunEvent): Record<string, any> | null {
  const details = event.details
  if (!details || typeof details !== 'object') return null
  const out: Record<string, any> = {}
  for (const [k, v] of Object.entries(details)) {
    if (HIDDEN_DETAIL_KEYS.has(k) || v == null) continue
    if (k === 'details' && typeof v === 'object' && !Array.isArray(v)) {
      const nested: Record<string, any> = {}
      for (const [nk, nv] of Object.entries(v)) {
        if (HIDDEN_DETAIL_KEYS.has(nk) || nv == null) continue
        if (typeof nv === 'object' && !Array.isArray(nv) && Object.keys(nv).length === 0) continue
        if (Array.isArray(nv) && nv.length === 0) continue
        nested[nk] = nv
      }
      if (Object.keys(nested).length) out[k] = nested
      continue
    }
    if (typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length === 0) continue
    if (Array.isArray(v) && v.length === 0) continue
    out[k] = v
  }
  return Object.keys(out).length ? out : null
}

function eventScreenshots(event: RunEvent): Array<{ filename: string; label: string; url: string }> {
  if (!props.runId || !event.details || typeof event.details !== 'object') return []
  const sources = [event.details, event.details.details, event.details.task_phase]
  const seen = new Set<string>()
  const shots: Array<{ filename: string; label: string; url: string }> = []
  for (const src of sources) {
    if (!src || typeof src !== 'object') continue
    for (const [key, label] of SCREENSHOT_FIELDS) {
      const value = (src as Record<string, any>)[key]
      if (typeof value === 'string' && value.endsWith('.png') && !seen.has(value)) {
        seen.add(value)
        shots.push({
          filename: value,
          label,
          url: apiPath(`/runs/${encodeURIComponent(props.runId)}/artifact?name=${encodeURIComponent(value)}`),
        })
      }
    }
  }
  return shots
}

function scrolled() {
  const el = list.value
  if (el && props.visible) {
    following.value = el.scrollHeight - el.scrollTop - el.clientHeight <= 40
  }
}

async function followLatest() {
  following.value = true
  await nextTick()
  if (list.value && props.visible) {
    list.value.scrollTop = list.value.scrollHeight
  }
}

watch(
  [() => entries.value.at(-1)?.id, () => props.visible],
  async () => {
    if (!props.visible || !following.value) return
    await nextTick()
    if (list.value && props.visible && following.value) {
      list.value.scrollTop = list.value.scrollHeight
    }
  },
  { immediate: true }
)
</script>
<template>
  <div class="timeline-wrap">
    <div v-if="!following && entries.length" class="follow-banner">
      <span>已暂停自动跟随（向上翻阅中）</span>
      <NButton size="tiny" type="primary" secondary @click="followLatest">↓ 回到最新日志</NButton>
    </div>
    <div ref="list" class="stage-list" @scroll="scrolled">
      <div v-for="event in entries" :key="event.id" :class="['stage-line', event.level]">
        <time>{{ new Date(event.created_at * 1000).toLocaleTimeString('zh-CN', { hour12: false }) }}</time>
        <div class="stage-body">
          <div class="stage-head">
            <span class="stage-msg">{{ eventHeadline(event) }}</span>
            <span v-if="phaseBadge(event)" class="phase-badge">{{ phaseBadge(event) }}</span>
          </div>
          <span v-if="eventContext(event)" class="route-summary">{{ eventContext(event) }}</span>
          <div v-if="eventScreenshots(event).length" class="shot-links">
            <a v-for="shot in eventScreenshots(event)" :key="shot.filename" :href="shot.url" target="_blank" rel="noopener">{{ shot.label }}</a>
          </div>
          <details v-if="visibleDetails(event) || eventHeadline(event) !== event.message" class="stage-details" @toggle="toggleDetails(event.id, $event)">
            <summary>诊断详情</summary>
            <p v-if="expanded.has(event.id) && eventHeadline(event) !== event.message">{{event.message}}</p>
            <EventFields v-if="expanded.has(event.id) && visibleDetails(event)" :value="visibleDetails(event)!"/>
            <div v-if="expanded.has(event.id) && eventScreenshots(event).length" class="stage-shots">
            <figure v-for="shot in eventScreenshots(event)" :key="shot.filename" class="stage-shot">
              <a :href="shot.url" target="_blank" rel="noopener">
                <img :src="shot.url" :alt="shot.label" loading="lazy"/>
              </a>
              <figcaption>
                <span>{{ shot.label }}</span>
                <span class="shot-actions">
                  <a :href="shot.url" target="_blank" rel="noopener">查看原图</a>
                  <a :href="shot.url" :download="shot.filename">下载截图</a>
                </span>
              </figcaption>
            </figure>
            </div>
          </details>
        </div>
      </div>
      <p v-if="!entries.length" class="helper">{{ diagnostic ? '暂无诊断条目' : '暂无执行日志' }}</p>
    </div>
  </div>
</template>
<style scoped>
.timeline-wrap{position:relative}
.follow-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 14px;margin:8px 0;background:var(--accent-soft);border:1px solid var(--accent-border);border-radius:8px;font-size:13.5px;color:var(--accent)}
.stage-list{max-height:600px;overflow:auto;padding-right:6px}
.stage-line{display:grid;grid-template-columns:82px minmax(0,1fr);gap:6px 14px;padding:12px 4px;border-bottom:1px solid var(--border);font-size:14.5px;line-height:1.6;color:var(--text)}
.stage-line time{color:var(--muted);font-variant-numeric:tabular-nums;font-size:13.5px;padding-top:1px}
.stage-body{min-width:0;display:flex;flex-direction:column;gap:3px}
.stage-head{display:flex;align-items:center;flex-wrap:wrap;gap:8px 10px}
.stage-msg{word-break:break-word;font-weight:500}
.stage-line.warning .stage-msg{color:var(--warning-text)}
.stage-line.error .stage-msg{color:#ef4444;font-weight:600}
.phase-badge{font-size:12px;line-height:1.2;padding:2px 8px;border-radius:999px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent);font-weight:600;white-space:nowrap}
.route-summary,.stage-details summary,.shot-links{font-size:13px;color:var(--muted)}
.stage-details summary{cursor:pointer;width:fit-content}
.stage-details[open]{padding:8px 12px;border-radius:8px;background:var(--surface-muted);border:1px solid var(--border)}
.shot-links{display:flex;gap:10px;flex-wrap:wrap}
.shot-links a{color:var(--accent)}
.stage-shots{display:flex;flex-wrap:wrap;gap:12px}
.stage-shot{margin:0;max-width:360px;border:1px solid var(--border);border-radius:8px;overflow:hidden;background:var(--surface-muted)}
.stage-shot img{display:block;width:100%;max-height:220px;object-fit:contain;background:#0b1018}
.stage-shot figcaption{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:6px 10px;font-size:12.5px;color:var(--muted)}
.shot-actions{display:flex;gap:10px;white-space:nowrap}
.shot-actions a{color:var(--accent);text-decoration:none}
.shot-actions a:hover{text-decoration:underline}
</style>
