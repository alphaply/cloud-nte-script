<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { NButton } from 'naive-ui'
import { type RunEvent } from './api'
import { diagnosticEvent } from './runPresentation'
import EventFields from './EventFields.vue'

const props = defineProps<{ events: RunEvent[]; diagnostic: boolean; visible: boolean }>()
const entries = computed(() => props.events.filter(e => diagnosticEvent(e) === props.diagnostic))
const list = ref<HTMLElement>()
const following = ref(true)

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
        <span>{{ event.message }}</span>
        <details v-if="Object.keys(event.details).length">
          <summary>详细记录</summary>
          <EventFields :value="event.details"/>
        </details>
      </div>
      <p v-if="!entries.length" class="helper">{{ diagnostic ? '暂无诊断条目' : '暂无执行日志' }}</p>
    </div>
  </div>
</template>
<style scoped>
.timeline-wrap{position:relative}
.follow-banner{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:7px 12px;margin:8px 0;background:var(--accent-soft);border:1px solid var(--accent-border);border-radius:8px;font-size:12px;color:var(--accent)}
.stage-list{max-height:420px;overflow:auto;padding-right:4px}
.stage-line{display:grid;grid-template-columns:75px minmax(0,1fr);gap:5px 10px;padding:9px 0;border-bottom:1px solid var(--border);font-size:13px;color:var(--text)}
.stage-line time{color:var(--muted);font-variant-numeric:tabular-nums}
.stage-line.warning>span{color:var(--warning-text)}.stage-line.error>span{color:#ef4444}
.stage-line details,.stage-line pre{grid-column:2}.stage-line summary{color:var(--muted);font-size:12px;cursor:pointer}
.stage-line pre{overflow:auto;max-height:250px;margin:8px 0;background:var(--code-bg);color:var(--text-secondary);border:1px solid var(--border);border-radius:6px;padding:12px;font-size:12px}
</style>
