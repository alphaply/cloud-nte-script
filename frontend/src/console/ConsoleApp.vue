<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  AlertTriangle, ArrowLeft, Braces, CircleDot, ClipboardList, Copy, Crosshair,
  Ellipsis, Eye, Flag, Gamepad2, Maximize2, MessagesSquare, Minimize2,
  OctagonPause, PanelRight, Power, RefreshCw, Scan, Square, X,
} from 'lucide-vue-next'
import AgentChatPanel from './AgentChatPanel.vue'
import ToolInspectorPanel from './ToolInspectorPanel.vue'
import CoDevPanel from './CoDevPanel.vue'
import DiagnosticsLogPanel from './DiagnosticsLogPanel.vue'
import GameStage from './GameStage.vue'
import { formatElapsed } from './frameHealth'
import {
  canStartDemo, connect, copy, idle, markDemoCheckpoint, mine, myDemo, notice, readonly, release,
  request, saveDemoQuick, session, startDemoQuick, take, type Source,
} from './wsClient'

const tabs = [
  { name: 'Agent', icon: MessagesSquare },
  { name: '调试', icon: Braces },
  { name: '日志', icon: ClipboardList },
]
const selected = ref(0)
const drawerOpen = ref(false)
const menuOpen = ref(false)
const inspect = ref(false)
const showResultCard = ref(false)
const isFullscreen = ref(false)
const tools = ref<InstanceType<typeof CoDevPanel>>()
const stage = ref<InstanceType<typeof GameStage>>()
const menuRef = ref<HTMLElement>()

const status = computed(() => session.status)
const recordingDemo = computed(() => Boolean(session.connected && status.value.recording && status.value.demo))
const errorLogsCount = computed(() => session.logs.filter(l => l.level === 'error').length)
const activeBundle = computed(() => {
  if (recordingDemo.value) return null
  return status.value.last_demo || session.lastDemoResult?.bundle
})
const resultPath = computed(() => activeBundle.value?.bundle_dir || session.lastDemoResult?.macro)

let recordStartMs = 0
const recordElapsed = ref(0)
watch(recordingDemo, active => {
  if (active) {
    const elapsed = status.value.demo_info?.elapsed_ms || 0
    recordStartMs = Date.now() - elapsed
    recordElapsed.value = elapsed / 1000
    showResultCard.value = false
  } else {
    recordStartMs = 0
    recordElapsed.value = 0
  }
}, { immediate: true })

watch(() => session.lastDemoResult, result => {
  if (result) showResultCard.value = true
})
watch(() => status.value.last_demo?.bundle_dir, path => {
  if (path && status.value.last_demo?.status === 'draft') {
    if (!session.error) session.feedback = ''
    showResultCard.value = true
  }
})
watch(() => status.value.demo_error, error => { if (error) notice(error, true) })
watch(() => session.picking, picking => { if (picking) drawerOpen.value = false })
watch(() => session.roi, region => {
  if (region) showResultCard.value = false
})

const badge = computed(() => {
  const s = status.value
  if (!session.connected) return '未连接'
  if (readonly) return '只读观看'
  if (s.recording) {
    if (s.demo) {
      const info = s.demo_info
      const frames = info?.capture_frames ? ` · ${info.frames_saved} 帧` : ''
      return `录制中 ${formatElapsed(recordElapsed.value)}${frames}`
    }
    return '营地录制中'
  }
  if (s.source?.ok === false) return '语法错误'
  if (s.active) return mine.value ? '操控中' : `${s.owner?.slice(0, 6)} 操控中`
  if (!s.ready) return '准备中'
  if (s.checking_idle) return '检查停留画面'
  return ({
    HUMAN_PAUSED_AGENT: 'Agent 已暂停',
    WORKFLOW_RUNNING: '执行编排',
    AGENT_RUNNING: 'Agent 运行中',
    AGENT_WAITING_APPROVAL: '等待审批',
    STOPPING: '正在退出',
  } as Record<string, string>)[s.state] || '观察中'
})

const badgeTone = computed(() => {
  if (!session.connected) return 'warn'
  if (status.value.recording) return 'recording'
  if (status.value.source?.ok === false) return 'danger'
  if (status.value.approval_id) return 'warn'
  if (mine.value || status.value.agent?.running || status.value.running) return 'operating'
  return 'idle'
})

const fpsLabel = computed(() => {
  if (!session.connected) return ''
  if (!session.live) return '等待视频'
  return session.staticFrame || !session.fps ? '静止' : `${session.fps} FPS`
})

let close: () => void
let toast = 0
let clockTimer = 0
const deadline = ref(0)
const now = ref(Date.now())
const left = computed(() => Math.max(0, Math.ceil((deadline.value - now.value) / 1000)))
const clock = computed(() => formatElapsed(left.value))

watch(status, s => {
  now.value = Date.now()
  deadline.value = s.remaining_seconds == null ? 0 : now.value + s.remaining_seconds * 1000
})

function onDocClick(event: MouseEvent) {
  if (menuOpen.value && menuRef.value && !menuRef.value.contains(event.target as Node)) {
    menuOpen.value = false
  }
}
function onFullscreenChange() {
  isFullscreen.value = Boolean(document.fullscreenElement)
}

onMounted(() => {
  close = connect()
  clockTimer = window.setInterval(() => {
    now.value = Date.now()
    if (recordStartMs) recordElapsed.value = (now.value - recordStartMs) / 1000
  }, 1000)
  document.addEventListener('click', onDocClick)
  document.addEventListener('fullscreenchange', onFullscreenChange)
})
onBeforeUnmount(() => {
  clearInterval(clockTimer)
  clearTimeout(toast)
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  close()
})
watch([() => session.feedback, () => session.error], ([message]) => {
  clearTimeout(toast)
  if (message && !session.error) toast = window.setTimeout(() => { session.feedback = '' }, 5000)
})
watch(() => session.connected, ready => {
  if (!ready || readonly) return
  if (!session.status.source) request<Source>('reload_status').catch(notice)
})
watch(() => status.value.approval_id, id => {
  if (id && !readonly) {
    selected.value = 0
    menuOpen.value = false
    showResultCard.value = false
    drawerOpen.value = true
  }
}, { immediate: true })

function toggleDemo(event: MouseEvent) {
  if (event.detail > 1) return
  if (myDemo.value) void saveDemoQuick()
  else void startDemoQuick()
}
function toggleFullscreen() {
  menuOpen.value = false
  void stage.value?.toggleScreen()
}
function quit() {
  menuOpen.value = false
  const ok = window.confirm(
    '结束会话并退出当前云游戏？\n\n注意：仅关闭网页标签页不会停止云游戏和计费，点击确定后才会真正退出并释放账号。'
  )
  if (ok) request('quit').catch(notice)
}
function reload() {
  menuOpen.value = false
  request('schedule', { steps: [{ name: 'reload', snapshot: false }] }).catch(notice)
}
function checkSource() {
  request<Source>('reload_status')
    .then(src => notice(src.ok ? `源码正常 · ${(src.source_revision || '').slice(0, 8)}` : `语法错误：${src.file} 第 ${src.line} 行`, !src.ok))
    .catch(notice)
}
function copyShare() {
  menuOpen.value = false
  void copy(session.share)
}
function emergencyStop() {
  menuOpen.value = false
  release(true)
}
function pick(x: number, y: number) {
  selected.value = 1
  drawerOpen.value = true
  tools.value?.pick(x, y)
}
function openDebugForRoi() {
  selected.value = 1
  drawerOpen.value = true
  tools.value?.openRoi()
}
function fillDemoToWorkflow() {
  if (!session.lastDemoResult) return
  selected.value = 1
  drawerOpen.value = true
  tools.value?.loadDemo(session.lastDemoResult.sequence)
  showResultCard.value = false
}
</script>

<template>
  <div class="console" :class="{ 'is-readonly': readonly, 'drawer-open': drawerOpen }">
    <header>
      <div class="head-left">
        <a v-if="!readonly && session.hosted" class="icon-link" href="/" target="_blank" rel="noopener noreferrer" title="返回工作台" aria-label="工作台">
          <ArrowLeft :size="17" />
        </a>
        <h1 class="brand-title"><Scan :size="18" class="brand-icon" /><span>异环</span></h1>
        <span
          class="status-pill"
          :class="badgeTone"
          :title="status.source?.ok === false ? `语法检查失败 ${status.source.file} 第 ${status.source.line} 行 ${status.source.error}` : status.message"
        >
          <CircleDot v-if="status.recording" :size="13" class="rec-pulse" />
          <Gamepad2 v-else-if="mine" :size="13" />
          <Eye v-else :size="13" />
          <span>{{ badge }}</span>
          <span v-if="fpsLabel" class="pill-sep">·</span>
          <span v-if="fpsLabel" class="pill-fps" :class="{ live: session.live }">{{ fpsLabel }}</span>
        </span>
        <span
          v-if="!readonly && deadline"
          class="timer-pill"
          :class="{ warn: left <= 120 }"
          title="本次会话到时自动退出；关闭标签页不会停止计时。"
        >剩余 {{ clock }}</span>
        <span
          v-else-if="!readonly && status.ready && session.connected"
          class="timer-pill"
          title="仍受可用云时长限制；关闭标签页后会话继续，退出请点「结束会话」。"
        >不限时</span>
      </div>

      <div v-if="!readonly" class="head-center">
        <button
          class="bar-btn"
          :class="{ primary: !mine, active: mine }"
          :disabled="!session.connected || session.acquiring || (!mine && (!status.ready || !session.live))"
          @click="take"
        >
          <Gamepad2 :size="15" />
          <span>{{ mine ? '交还 (F8)' : status.active ? '请求接管' : '接管操控' }}</span>
        </button>

        <button
          class="bar-btn"
          :class="myDemo ? 'rec-stop' : 'quiet-bordered'"
          :disabled="myDemo ? session.recordingBusy : !canStartDemo"
          :title="myDemo ? '停止录制并保存示范' : '一键接管并录制示范，保存后交还自动取得的控制权。原帧和脱敏选项见调试抽屉。'"
          @click="toggleDemo"
        >
          <Square v-if="myDemo" :size="13" fill="currentColor" />
          <CircleDot v-else :size="15" />
          <span>{{ myDemo ? '停止保存' : '录制示范' }}</span>
        </button>

        <button
          v-if="myDemo"
          class="bar-btn quiet-bordered"
          :disabled="session.recordingBusy"
          title="记录当前画面检查点"
          aria-label="标点"
          @click="markDemoCheckpoint()"
        >
          <Flag :size="14" />
          <span class="hide-sm">标点</span>
        </button>

        <button
          class="bar-btn quiet-bordered drawer-toggle"
          aria-label="抽屉"
          :class="{ selected: drawerOpen }"
          :aria-expanded="drawerOpen"
          @click="drawerOpen = !drawerOpen"
        >
          <PanelRight :size="15" />
          <span>抽屉</span>
          <i v-if="status.approval_id" class="dot pending" title="有待审批操作" />
          <span v-else-if="errorLogsCount" class="err-badge" :title="`${errorLogsCount} 条错误日志`">{{ errorLogsCount }}</span>
        </button>
      </div>

      <div v-if="!readonly" class="head-right">
        <div ref="menuRef" class="more-wrap">
          <button
            class="bar-btn icon quiet-bordered"
            aria-label="更多操作"
            :aria-expanded="menuOpen"
            title="更多操作"
            @click="menuOpen = !menuOpen"
          >
            <Ellipsis :size="17" />
          </button>
          <div v-if="menuOpen" class="more-menu" role="menu">
            <button role="menuitem" :disabled="!session.connected" @click="copyShare">
              <Copy :size="14" />复制旁观链接
            </button>
            <button role="menuitem" @click="toggleFullscreen">
              <Minimize2 v-if="isFullscreen" :size="14" /><Maximize2 v-else :size="14" />
              {{ isFullscreen ? '退出全屏' : '画面全屏' }}
            </button>
            <button role="menuitem" :disabled="!idle" @click="reload">
              <RefreshCw :size="14" />热加载模块
            </button>
            <button role="menuitem" :disabled="!session.connected" @click="checkSource">
              <Braces :size="14" />检查源码
              <code v-if="status.source?.source_revision" class="menu-rev">{{ status.source.source_revision.slice(0, 8) }}</code>
            </button>
            <hr />
            <button role="menuitem" class="danger-text" :disabled="!session.connected" @click="emergencyStop">
              <OctagonPause :size="14" />急停 <kbd>F8</kbd>
            </button>
          </div>
        </div>
        <button
          class="bar-btn danger-solid"
          :disabled="!session.connected"
          title="退出云游戏并停止计费（关闭网页不会退出）"
          @click="quit"
        >
          <Power :size="15" />
          <span>结束会话</span>
        </button>
      </div>
    </header>

    <main>
      <GameStage ref="stage" @pick="pick" @open-debug="openDebugForRoi" />

      <aside v-if="readonly" class="readonly-aside">
        <DiagnosticsLogPanel />
      </aside>

      <aside v-else v-show="drawerOpen" class="drawer" aria-label="协作抽屉">
        <nav aria-label="抽屉标签">
          <button
            v-for="(tab, i) in tabs"
            :key="tab.name"
            :aria-pressed="selected === i"
            @click="selected = i"
          >
            <component :is="tab.icon" :size="15" />
            <span>{{ tab.name }}</span>
            <i v-if="i === 0 && status.approval_id" class="dot pending" />
            <span v-else-if="i === 2 && errorLogsCount" class="err-badge">{{ errorLogsCount }}</span>
          </button>
          <button class="drawer-close quiet icon" aria-label="收起抽屉" title="收起抽屉" @click="drawerOpen = false">
            <X :size="16" />
          </button>
        </nav>

        <div class="panel chat-panel" v-show="selected === 0">
          <AgentChatPanel />
        </div>

        <div class="panel" v-show="selected === 1">
          <CoDevPanel ref="tools" />
          <details class="inspector" @toggle="inspect = ($event.target as HTMLDetailsElement).open">
            <summary>工具、记忆与源码</summary>
            <div class="stack">
              <div class="row">
                <code class="flex">{{ status.source?.source_revision || '—' }}</code>
                <button @click="checkSource">检查源码</button>
              </div>
              <small>{{ status.source?.scope || '热加载仅替换任务模块，诊断台本身变更需重启。' }}</small>
              <ToolInspectorPanel v-if="inspect" />
            </div>
          </details>
        </div>

        <DiagnosticsLogPanel v-show="selected === 2" />
      </aside>
    </main>

    <div class="feedback-stack" :class="{ 'above-roi': !mine && session.roi }">
      <section
        v-if="!readonly && !recordingDemo && showResultCard && resultPath"
        class="demo-result-card"
        :class="{ draft: activeBundle?.status === 'draft' }"
        role="status"
      >
        <div class="row result-head">
          <AlertTriangle v-if="activeBundle?.status === 'draft'" :size="16" class="warn" />
          <CircleDot v-else :size="16" class="live" />
          <strong>
            {{ activeBundle?.status === 'draft' ? '已自动保留草稿数据包' : '示范录制已保存' }}
          </strong>
          <small v-if="activeBundle">
            {{ activeBundle.trace_count }} 动作 · {{ activeBundle.frames_saved }} 帧原图
            <template v-if="activeBundle.limit_reached">（已达上限）</template>
          </small>
          <button class="quiet icon" aria-label="关闭提示" @click="showResultCard = false"><X :size="14" /></button>
        </div>
        <div class="row result-actions">
          <code class="ellipsis flex" :title="resultPath">{{ resultPath }}</code>
          <button @click="copy(resultPath)"><Copy :size="13" />复制路径</button>
          <button v-if="session.lastDemoResult" @click="fillDemoToWorkflow"><Crosshair :size="13" />填入编排</button>
        </div>
      </section>

      <output v-if="session.feedback" :class="{ error: session.error }" @click="session.feedback = ''">
        {{ session.feedback }}<X :size="14" />
      </output>
    </div>
  </div>
</template>
