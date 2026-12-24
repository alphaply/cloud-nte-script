<script setup lang="ts">
import { computed } from 'vue'
import type { RunEvent } from './api'
import { runtimeMetrics } from './runPresentation'
import SystemPerformance from './SystemPerformance.vue'
const props=defineProps<{runId:string;result:Record<string,any>;events?:RunEvent[];current?:Record<string,any>}>()
const metrics=computed(()=>runtimeMetrics(props.result,props.events || []))
function metricValue(key:string,kind='mean') {
  const value=metrics.value?.summary?.[key]?.[kind] ?? metrics.value?.latest?.[key]
  return typeof value==='number'?Math.round(value*10)/10:'—'
}
</script>
<template><SystemPerformance :run-id="runId" :metrics="current"/>
<details v-if="metrics" class="raw-result"><summary>运行资源与识别耗时</summary><p class="helper">{{metrics.legacy?'历史记录：显示最近保留的样本。':'本轮累计采样汇总，失败或中断后仍保留。'}}此处仅记录运行性能，不代表奖励已领取。</p><div class="report-table"><table><thead><tr><th>进程 CPU {{metrics.legacy?'最近值':'均值'}}</th><th>进程树 RSS 峰值</th><th>取帧{{metrics.legacy?'最近值':'均值'}}</th><th>OCR {{metrics.legacy?'最近值':'均值'}}</th></tr></thead><tbody><tr><td>{{metricValue('tree_cpu_percent')}}%</td><td>{{metricValue('tree_rss_mb','max')}} MiB</td><td>{{metricValue('screenshot_ms')}} ms</td><td>{{metricValue('ocr_ms')}} ms</td></tr></tbody></table></div>
  <p v-if="metrics.summary?.cgroup_memory_mb" class="helper">
    cgroup 内存采样峰值 {{metricValue('cgroup_memory_mb', 'max')}} MiB<template v-if="metrics.latest?.cgroup_limit_mb">，上限 {{metrics.latest.cgroup_limit_mb}} MiB</template>。包含同组服务、并发任务和缓存。
  </p>
  <small>CPU 100% 约为一个逻辑核。进程树 RSS 会重复计算共享内存。没有采样的项目显示 —。</small>
</details>
</template>
<style scoped>
.raw-result{margin-top:20px;min-width:0}
.report-table{max-width:100%;overflow:auto;margin:12px 0}
.report-table table{width:100%;border-collapse:collapse}
.report-table th,.report-table td{text-align:left;padding:8px;border-bottom:1px solid var(--border)}
</style>
