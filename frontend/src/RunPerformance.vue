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
<details v-if="metrics" class="raw-result"><summary>运行资源与识别耗时</summary><p class="helper">{{metrics.legacy?'历史记录：显示最近保留的样本。':'本轮累计采样汇总，失败或中断后仍保留。'}}此处仅记录运行性能，不代表奖励已领取。</p><div class="report-table"><table><thead><tr><th>进程 CPU {{metrics.legacy?'最近值':'均值'}}</th><th>内存峰值</th><th>取帧{{metrics.legacy?'最近值':'均值'}}</th><th>OCR {{metrics.legacy?'最近值':'均值'}}</th></tr></thead><tbody><tr><td>{{metricValue('tree_cpu_percent')}}%</td><td>{{metricValue('tree_rss_mb','max')}} MB</td><td>{{metricValue('screenshot_ms')}} ms</td><td>{{metricValue('ocr_ms')}} ms</td></tr></tbody></table></div><small>CPU 100% 约为一个逻辑核；没有采样的项目显示 —。</small></details>
</template>
<style scoped>
.raw-result{margin-top:20px;min-width:0}
.report-table{max-width:100%;overflow:auto;margin:12px 0}
.report-table table{width:100%;border-collapse:collapse}
.report-table th,.report-table td{text-align:left;padding:8px;border-bottom:1px solid var(--border)}
</style>
