<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { readonly, session } from './wsClient'
const filter = ref('')
const list = ref<HTMLOListElement>()
const entries = computed(() => session.logs.filter(e => !filter.value || e.level === filter.value))
watch(entries, async () => {
  const el = list.value
  if (!el || el.scrollHeight-el.scrollTop > el.clientHeight+12) return
  await nextTick(); el.scrollTop = el.scrollHeight
})
</script>

<template>
  <section class="log-panel">
    <div class="row"><strong>执行日志</strong><small>{{ entries.length }} 条</small>
      <select v-if="!readonly" v-model="filter" aria-label="日志级别" class="compact">
        <option value="">全部级别</option><option value="info">信息</option>
        <option value="warning">警告</option><option value="error">错误</option>
      </select>
    </div>
    <ol ref="list" aria-live="polite">
      <li v-for="line in entries" :key="line.id" :class="line.level">
        <time>{{ line.time }}</time><span>{{ line.level === 'error' ? '错误 · ' : line.level === 'warning' ? '警告 · ' : '' }}{{ line.message }}</span>
      </li>
      <li v-if="!entries.length">等待日志…</li>
    </ol>
  </section>
</template>
