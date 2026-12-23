<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Search } from 'lucide-vue-next'
import AgentMemory from './AgentMemory.vue'
import { notice, request, session, toolLabels, type AgentTool } from './wsClient'

const tools = ref<AgentTool[]>([])
const query = ref('')
const storage = computed(() => session.status.storage)
const mib = (bytes: number) => (bytes / 1024 ** 2).toFixed(1)
const levels = { L0: '键鼠与等待', L1: '视觉与连续动作', L2: '本地技能', L3: '协作与结束' }
const numbered = (name: string) => name === 'zoom_inspect' || name === 'click_mark'
const direct = computed(() => tools.value.filter(t => !numbered(t.name)).length)
const groups = computed(() => {
  const term = query.value.trim().toLowerCase()
  return Object.entries(levels).map(([level, title]) => ({
    level, title, items: tools.value.filter(t => t.level === level &&
      [t.name, toolLabels[t.name], t.description, title, level].join(' ').toLowerCase().includes(term)),
  })).filter(group => group.items.length)
})
function policy(tool: AgentTool) {
  if (tool.name === 'ask_human') return '等待回复'
  if (tool.risk === 'confirm') return '始终确认'
  if (!tool.mutated) return '无游戏输入'
  return 'YOLO 自动'
}
async function refresh() {
  if (!session.connected) return
  try { tools.value = await request<AgentTool[]>('agent_tools_list') }
  catch (e) { notice(e) }
}
watch([() => session.connected, () => session.status.agent?.running, () => session.messages.at(-1)?.tool_result], refresh, { immediate: true })
</script>

<template>
  <AgentMemory />
  <div class="row"><strong class="flex">Agent 工具 · {{ tools.length }}</strong><button @click="refresh" :disabled="!session.connected">刷新统计</button></div>
  <p class="tool-note">直接看图可用 {{ direct }} 项，视觉编号可用 {{ tools.length }} 项。YOLO 自动操作普通界面，敏感目标和不明弹窗仍需确认。</p>
  <label class="tool-search">
    <Search :size="16" />
    <input type="search" v-model="query" aria-label="搜索工具" placeholder="搜索动作、用途或工具名" />
  </label>
  <div class="tool-list">
    <p v-if="!groups.length && query">没有匹配的工具</p>
    <section v-for="group in groups" :key="group.level">
      <h3>{{ group.title }} <small>· {{ group.items.length }}</small></h3>
      <article v-for="tool in group.items" :key="tool.name">
        <div class="row">
          <strong>{{ toolLabels[tool.name] || tool.name }}</strong>
          <code class="flex">{{ tool.name }}</code>
          <small :class="{ warning: tool.risk === 'confirm' }">{{ policy(tool) }}</small>
        </div>
        <p>{{ tool.description }}</p>
        <small v-if="numbered(tool.name)">仅视觉编号 · </small>
        <small>{{ tool.count }} 次<span v-if="tool.count"> · 合计 {{ (tool.duration_ms / 1000).toFixed(1) }} 秒，含等待</span></small>
      </article>
    </section>
  </div>
  <section v-if="storage" class="storage-summary">
    <div class="row"><strong class="flex">诊断台存储</strong><small>启动时统计</small></div>
    <p>根目录 {{ mib(storage.root_bytes) }} MiB，含已登记临时文件 {{ mib(storage.tracked_bytes) }} MiB。</p>
    <p>新自动截图和日志保留 {{ storage.days }} 天，清理时最多保留 {{ storage.limit_bytes / 1024 ** 2 }} MiB。历史文件和手动命名的截图不参与。对话仅保存在本次会话中。</p>
  </section>
</template>

<style scoped>
.tool-note { margin: 5px 0 12px }
.tool-search { display: flex; align-items: center; gap: 8px; background: var(--base); border: 1px solid var(--line); border-radius: 8px; padding-left: 10px }
.tool-search:focus-within { border-color: var(--accent) }
.tool-search input { flex: 1; min-width: 0; border: 0; background: transparent; padding: 7px 8px 7px 0; outline: none }
.tool-list code { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; flex-basis: 100px }
.tool-list small { font-weight: 400 }
.storage-summary { margin-top: 12px }
</style>
