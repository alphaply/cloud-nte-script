<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NConfigProvider, NTag, darkTheme } from 'naive-ui'
import { Copy, Eye, OctagonPause, Power, RefreshCw, TerminalSquare } from 'lucide-vue-next'
import AgentChatPanel from './AgentChatPanel.vue'
import ToolInspectorPanel from './ToolInspectorPanel.vue'
import CoDevPanel from './CoDevPanel.vue'
import DiagnosticsLogPanel from './DiagnosticsLogPanel.vue'
import GameStage from './GameStage.vue'
import { connect, copy, idle, mine, notice, readonly, release, request, session, type Source } from './wsClient'

const tabs = ['💬 游戏 Agent', '🛠️ 协同开发', '🧰 工具', '📜 日志']
const selected = ref(1), tools = ref<InstanceType<typeof CoDevPanel>>()
const badge = computed(() => {
  const s = session.status
  if (readonly) return '只读旁观'
  if (!session.connected) return '未连接'
  if (s.active) return mine.value ? (s.recording ? '录制中' : '操控中') : `${s.owner?.slice(0,6)} 操控中`
  return ({ HUMAN_PAUSED_AGENT: 'Agent 已暂停', WORKFLOW_RUNNING: '编排执行', AGENT_RUNNING: 'Agent 执行', AGENT_WAITING_APPROVAL: '等待审批', STOPPING: '正在退出' } as Record<string,string>)[s.state] || '安全观看'
})
let close: () => void
onMounted(() => { close = connect() })
onBeforeUnmount(() => close())
watch(() => session.connected, ready => {
  if (!ready || readonly) return
  if (session.status.agent) selected.value = 0
  if (!session.status.source) request<Source>('reload_status').catch(notice)
})
watch(() => session.status.approval_id, id => { if (id) selected.value = 0 })
function quit() {
  if (window.confirm('结束诊断并退出当前云游戏会话？')) request('quit').catch(notice)
}
function reload() {
  request('schedule', { steps: [{ name: 'reload', snapshot: false }] }).catch(notice)
}
function pick(x: number,y: number) { selected.value = 1; tools.value?.pick(x,y) }
</script>

<template>
  <NConfigProvider :theme="darkTheme" class="console">
    <header>
      <h1><TerminalSquare :size="22"/>异环诊断台</h1>
      <span id="status" :class="{live:session.live}">{{ session.live ? `实时 · ${session.fps} FPS` : '等待视频' }}</span>
      <NTag round :bordered="false" :type="mine ? 'warning' : 'info'"><Eye :size="13"/> {{ badge }}</NTag>
      <template v-if="!readonly">
        <button class="danger" @click="release(true)" :disabled="!session.connected" title="F8 或双击 Esc"><OctagonPause :size="15"/>急停 F8</button>
        <span class="spacer" />
        <button @click="copy(session.share)" :disabled="!session.share"><Copy :size="14"/>复制旁观链接</button>
        <button @click="reload" :disabled="!idle" :title="session.status.source?.scope"><RefreshCw :size="14"/>热加载 <code>{{ session.status.source?.source_revision?.slice(0,8) || '—' }}</code></button>
        <button @click="quit" :disabled="!session.connected"><Power :size="14"/>结束诊断</button>
      </template>
    </header>
    <main>
      <GameStage @pick="pick" />
      <aside>
        <template v-if="!readonly">
          <nav aria-label="协作栏"><button v-for="(tab,i) in tabs" :key="tab" @click="selected=i" :aria-pressed="selected===i">{{ tab }}</button></nav>
          <div class="panel chat-panel" v-show="selected===0"><AgentChatPanel /></div>
          <div class="panel" v-show="selected===1"><CoDevPanel ref="tools" /></div>
          <div class="panel stack" v-show="selected===2">
            <strong>工具检查器</strong>
            <p>本页 {{ session.client.slice(0,6) }} · {{ session.status.state }}</p>
            <p>源码修订 <code>{{ session.status.source?.source_revision || '—' }}</code></p>
            <p>{{ session.status.source?.scope || '热加载仅替换任务模块，诊断台本身变更需重启。' }}</p>
            <button @click="request('reload_status').catch(notice)">检查源码（不加载）</button>
            <ToolInspectorPanel />
          </div>
        </template>
        <DiagnosticsLogPanel v-show="readonly || selected===3" />
      </aside>
    </main>
    <div class="status-bar">
      <span v-if="!session.connected" class="warning">连接已断开 · 等待重连</span>
      <span v-else-if="readonly">只读观看 · 执行日志</span>
      <template v-else>
        <span v-if="session.status.source?.ok===false" class="error">语法检查失败 {{ session.status.source.file }}:{{ session.status.source.line }} {{ session.status.source.error }}</span>
        <span v-else>{{ session.status.label ? `执行中 · ${session.status.label}` : session.status.message }}</span>
        <output :class="{error:session.error}" @click="session.feedback=''">{{ session.feedback }}</output>
      </template>
    </div>
  </NConfigProvider>
</template>
