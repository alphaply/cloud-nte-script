<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowLeft, MessagesSquare, Braces, ClipboardList, Copy, Eye, Gamepad2, OctagonPause,
  Power, RefreshCw, Scan, X,
} from 'lucide-vue-next'
import AgentChatPanel from './AgentChatPanel.vue'
import ToolInspectorPanel from './ToolInspectorPanel.vue'
import CoDevPanel from './CoDevPanel.vue'
import DiagnosticsLogPanel from './DiagnosticsLogPanel.vue'
import GameStage from './GameStage.vue'
import { connect, copy, idle, mine, notice, readonly, release, request, session, type Source } from './wsClient'

const tabs = [
  { name: '游戏 Agent', icon: MessagesSquare }, { name: '开发', icon: Braces }, { name: '日志', icon: ClipboardList },
]
const selected = ref(0), inspect = ref(false), tools = ref<InstanceType<typeof CoDevPanel>>()
const status = computed(() => session.status)
const badge = computed(() => {
  const s = status.value
  if (!session.connected) return '未连接'
  if (readonly) return '只读旁观'
  if (s.active) return mine.value ? (s.recording ? '录制中' : '手动操控') : `${s.owner?.slice(0,6)} 操控中`
  if (s.checking_idle) return '安全观看'
  return ({ HUMAN_PAUSED_AGENT: 'Agent 已暂停', WORKFLOW_RUNNING: '执行编排', AGENT_RUNNING: 'Agent 执行', AGENT_WAITING_APPROVAL: '等待审批', STOPPING: '正在退出' } as Record<string,string>)[s.state] || '安全观看'
})
let close: () => void
let toast = 0, clockTimer = 0
const deadline = ref(0), now = ref(Date.now())
const left = computed(() => Math.max(0, Math.ceil((deadline.value - now.value) / 1000)))
const clock = computed(() => {
  const seconds = left.value
  const digits = (n: number) => String(n).padStart(2, '0')
  return (seconds >= 3600 ? Math.floor(seconds / 3600) + ':' : '')
    + digits(Math.floor(seconds % 3600 / 60)) + ':' + digits(seconds % 60)
})
watch(status, s => {
  now.value = Date.now()
  deadline.value = s.remaining_seconds == null ? 0 : now.value + s.remaining_seconds * 1000
})
onMounted(() => {
  close = connect()
  clockTimer = window.setInterval(() => { now.value = Date.now() }, 1000)
})
onBeforeUnmount(() => { clearInterval(clockTimer); clearTimeout(toast); close() })
watch(() => session.feedback, message => {
  clearTimeout(toast)
  if (message && !session.error) toast = window.setTimeout(() => { session.feedback = '' }, 5500)
})
watch(() => session.connected, ready => {
  if (!ready || readonly) return
  selected.value = 0
  if (!session.status.source) request<Source>('reload_status').catch(notice)
})
watch(() => status.value.approval_id, id => { if (id) selected.value = 0 })
function quit() {
  if (window.confirm('结束诊断并退出当前云游戏会话？')) request('quit').catch(notice)
}
function reload() {
  request('schedule', { steps: [{ name: 'reload', snapshot: false }] }).catch(notice)
}
function pick(x: number,y: number) { selected.value = 1; tools.value?.pick(x,y) }
</script>

<template>
  <div class="console">
    <header>
      <a v-if="session.hosted" class="mobile-workspace" href="/" aria-label="工作台" target="_blank" rel="noopener noreferrer"><ArrowLeft :size="18"/></a>
      <h1><span class="brand"><Scan :size="21"/></span>异环<span class="brand-sub">云诊断台</span></h1>
      <span class="control-state" :class="{operating: mine || status.agent?.running}">
        <Gamepad2 v-if="mine" :size="15"/><Eye v-else :size="15"/>{{ badge }}
      </span>
      <span class="spacer" />
      <a v-if="session.hosted" class="workspace-link" href="/" target="_blank" rel="noopener noreferrer">工作台 ↗</a>
      <template v-if="!readonly">
        <button class="quiet secondary-action" title="复制旁观链接" aria-label="复制旁观链接" :disabled="!session.connected" @click="copy(session.share)"><Copy :size="15"/><span>旁观链接</span></button>
        <button class="quiet secondary-action" :disabled="!idle" :title="status.source?.scope || '热加载任务模块'" aria-label="热加载" @click="reload"><RefreshCw :size="15"/><span>热加载</span></button>
        <button class="quiet secondary-action" title="结束诊断" aria-label="结束诊断" :disabled="!session.connected" @click="quit"><Power :size="15"/><span>结束诊断</span></button>
        <button class="danger emergency" @click="release(true)" :disabled="!session.connected" title="按 F8 或双击 Esc 急停"><OctagonPause :size="16"/>急停 <kbd>F8</kbd></button>
      </template>
    </header>
    <main>
      <GameStage @pick="pick" />
      <aside>
        <template v-if="!readonly">
          <nav aria-label="协作栏">
            <button v-for="(tab,i) in tabs" :key="tab.name" @click="selected=i" :aria-pressed="selected===i">
              <component :is="tab.icon" :size="16"/>{{ tab.name }}
              <i v-if="i===0 && status.approval_id" class="dot pending"/>
            </button>
          </nav>
          <div class="panel chat-panel" v-show="selected===0"><AgentChatPanel /></div>
          <div class="panel" v-show="selected===1">
            <CoDevPanel ref="tools" />
            <details class="inspector" @toggle="inspect = ($event.target as HTMLDetailsElement).open">
              <summary>工具、记忆与源码</summary>
              <div class="stack">
                <div class="row"><code class="flex">{{ status.source?.source_revision || '—' }}</code>
                  <button @click="request('reload_status').catch(notice)">检查源码</button>
                </div>
                <small>{{ status.source?.scope || '热加载仅替换任务模块，诊断台本身变更需重启。' }}</small>
                <ToolInspectorPanel v-if="inspect" />
              </div>
            </details>
          </div>
        </template>
        <DiagnosticsLogPanel v-show="readonly || selected===2" />
      </aside>
    </main>
    <div class="status-bar">
      <span class="dot" :class="{online: session.connected}" />
      <span v-if="!session.connected" class="warning">连接已断开，正在等待重连</span>
      <span v-else-if="readonly">只读观看 · 键鼠不会传给游戏</span>
      <span v-else-if="status.source?.ok===false" class="error">语法检查失败 {{ status.source.file }} 第 {{ status.source.line }} 行 {{ status.source.error }}</span>
      <span v-else-if="status.agent?.running" class="ellipsis">{{ status.approval_id ? '等待确认' : '游戏 Agent 运行中，可随时补充要求或接管' }}</span>
      <span v-else class="ellipsis">{{ !status.ready ? '正在准备游戏会话' : status.checking_idle ? '正在检查停留画面' : status.label ? '执行中 · ' + status.label : status.message }}</span>
      <span class="spacer" />
      <span v-if="deadline && !readonly" class="time-left" :class="{ warning: left <= 120 }"
        title="本次诊断会话到时自动退出。关标签页不会停止计时。">会话剩余 {{ clock }}</span>
      <span v-else-if="!readonly && status.ready && session.connected" class="time-left"
        title="仍受可用云时长限制。关闭标签页后会话继续，需要退出时请点结束诊断。">会话不限时</span>
      <span v-if="!readonly && status.source?.source_revision" class="revision">源码 <code>{{ status.source.source_revision.slice(0,8) }}</code></span>
    </div>
    <output v-if="session.feedback" :class="{error:session.error}" @click="session.feedback=''">
      {{ session.feedback }}<X :size="15"/>
    </output>
  </div>
</template>
