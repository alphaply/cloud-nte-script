<script setup lang="ts">
import { ref, watch } from 'vue'
import { notice, request, session, type AgentTool } from './wsClient'

const tools = ref<AgentTool[]>([])
const risk = { safe: '安全', moderate: '中风险', confirm: '必须确认' }
async function refresh() {
  if (!session.connected) return
  try { tools.value = await request<AgentTool[]>('agent_tools_list') }
  catch (e) { notice(e) }
}
watch([() => session.connected, () => session.status.agent?.running, () => session.messages.at(-1)?.tool_result], refresh)
</script>

<template>
  <div class="row"><strong class="flex">Agent 工具</strong><button @click="refresh" :disabled="!session.connected">刷新统计</button></div>
  <p>建议模式不发送输入。单步逐次审批，协作可自动导航和推进普通对白，托管仍须确认敏感操作。耗时含等待批准。</p>
  <div class="tool-list">
    <article v-for="tool in tools" :key="tool.name">
      <div class="row"><small>{{ tool.level }}</small><code class="flex">{{ tool.name }}</code>
        <small :class="{warning: tool.risk === 'moderate', error: tool.risk === 'confirm'}">{{ risk[tool.risk] }}</small>
      </div>
      <p>{{ tool.description }}</p>
      <div class="row"><small class="flex">{{ tool.mutated ? '单步 / 协作 / 托管' : '所有等级 · 无输入' }}</small>
        <code>{{ tool.count }} 次 · {{ tool.duration_ms }} ms</code></div>
    </article>
  </div>
</template>
