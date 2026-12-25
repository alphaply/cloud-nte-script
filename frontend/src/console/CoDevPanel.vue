<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Copy } from 'lucide-vue-next'
import {
  canStartDemo, copy, idle, markDemoCheckpoint, mine, myDemo, notice, request, saveDemoQuick, session,
  startDemoQuick, type Shape, type Step,
} from './wsClient'
import WorkflowEditor from './WorkflowEditor.vue'

const editor = ref<InstanceType<typeof WorkflowEditor>>()
const roiPanel = ref<HTMLDetailsElement>()
const busy = ref(false)
const name = ref('draft')
const topic = ref('scene')
const checkpointLabel = ref('')
const withOcr = ref(true)
const match = ref(true)
const path = ref('')

const demo = computed(() => session.lastDemoResult)
const liveDemo = computed(() => (session.status.demo ? session.status.demo_info : undefined))
const latestBundle = computed(() =>
  !session.status.demo ? (session.status.last_demo || demo.value?.bundle) : undefined
)
const campRecording = computed(() => Boolean(session.status.recording && !session.status.demo))
const settingsLocked = computed(() => session.status.recording || session.recordingBusy || session.acquiring)
watch(myDemo, () => { checkpointLabel.value = '' })

async function analyze(type: string) {
  const region = session.roi
  busy.value = true
  path.value = ''
  session.hits = []
  try {
    const result = await request<{ hits?: Shape[]; path?: string }>(type, {
      region, name: name.value, topic: topic.value, with_ocr: withOcr.value, match: match.value,
    })
    if (type !== 'export_fixture' && region === session.roi) session.hits = result.hits || []
    else if (type === 'roi_ocr') return
    if (result.path) path.value = result.path
    notice(result.path || `识别到 ${session.hits.length} 项`)
  } catch (error) { notice(error) }
  finally { busy.value = false }
}

async function checkpoint() {
  const result = await markDemoCheckpoint(checkpointLabel.value)
  if (result) checkpointLabel.value = ''
}

async function recordCamp(type: 'record_begin' | 'record_save') {
  if (!mine.value || session.recordingBusy || session.status.demo) return
  session.recordingBusy = true
  try {
    const result = await request<string>(type, { id: session.lease }, 30000)
    if (!result) throw new Error('营地路线录制失败，请核对控制权状态')
    notice(result)
  } catch (error) { notice(error) }
  finally {
    session.recordingBusy = false
    if (document.activeElement instanceof HTMLButtonElement) document.activeElement.blur()
  }
}

defineExpose({
  openRoi: async () => {
    await nextTick()
    if (roiPanel.value) {
      roiPanel.value.open = true
      roiPanel.value.scrollIntoView({ block: 'start' })
    }
  },
  pick: (x: number, y: number) => editor.value?.pick(x, y),
  loadDemo: (step: Step) => editor.value?.loadDemo(step),
})
</script>

<template>
  <div class="stack">
    <details ref="roiPanel" :open="!!session.roi">
      <summary>ROI / OCR · 模板实验室</summary>
      <div class="stack">
        <small>在观察态拖动画面框选区域。识别使用新游戏帧，不使用预览图。</small>
        <div class="row">
          <code class="flex">{{ session.roi ? `(${session.roi.join(', ')})` : '尚未框选' }}</code>
          <button v-if="session.roi" @click="session.roi = null; session.hits = []">清除</button>
        </div>
        <div class="row">
          <button class="primary" :disabled="!idle || busy || !session.roi" @click="analyze('roi_ocr')">区域 OCR</button>
          <button v-if="session.roi" @click="copy(`(${session.roi.join(', ')})`)">复制区域</button>
        </div>
        <div class="row">
          <input class="flex" v-model="name" aria-label="模板名" placeholder="模板名">
          <label><input type="checkbox" v-model="match"> 测分</label>
          <button :disabled="!idle || busy || !session.roi" @click="analyze('capture_template')">保存模板</button>
        </div>
        <small v-if="busy">分析中…</small>
        <div v-for="(hit, i) in session.hits" :key="i" class="row hit">
          <span class="flex">{{ hit.text || `匹配 ${i + 1}` }}</span>
          <code>{{ hit.score?.toFixed(4) }}</code>
          <button :title="hit.code || '复制命中框'" @click="copy(hit.code || JSON.stringify(hit.box))">
            <Copy :size="13" />{{ hit.code ? '代码' : '框' }}
          </button>
        </div>
      </div>
    </details>

    <details :open="!!session.status.demo || !!latestBundle || !!demo">
      <summary>示范录制设置与产物{{ session.status.demo ? ' · 录制中' : '' }}</summary>
      <div class="stack">
        <small>可直接使用顶栏「录制示范」一键接管开录，这里用于调整名称、脱敏选项与查看产物。</small>
        <input v-model="session.demoName" aria-label="示范名称" placeholder="示范名称" maxlength="64" :disabled="settingsLocked">
        <div class="row">
          <label><input type="checkbox" v-model="session.demoCaptureFrames" :disabled="settingsLocked"> 同步保存操作前后原帧</label>
          <label><input type="checkbox" v-model="session.demoSanitize" :disabled="settingsLocked || !session.demoCaptureFrames"> 脱敏遮挡 UID/聊天</label>
        </div>
        <div class="row">
          <template v-if="myDemo">
            <input class="flex" v-model="checkpointLabel" aria-label="检查点备注" placeholder="检查点备注（可选）" :disabled="session.recordingBusy">
            <button :disabled="session.recordingBusy" @click="checkpoint">标记检查点</button>
            <button class="primary" :disabled="session.recordingBusy" @click="saveDemoQuick()">停止并导出</button>
          </template>
          <button v-else class="primary" :disabled="!canStartDemo" @click="startDemoQuick()">
            一键接管并录制示范
          </button>
        </div>
        <div v-if="liveDemo" class="stack">
          <small>
            已录输入 {{ liveDemo.event_count }}
            <template v-if="liveDemo.capture_frames"> · 动作 {{ liveDemo.trace_count }} · 原帧 {{ liveDemo.frames_saved }}</template>
            <span v-if="liveDemo.limit_reached" class="warning"> · 已达帧数/容量上限，仅续记事件</span>
          </small>
          <div v-if="liveDemo.bundle_dir" class="row">
            <code class="flex">{{ liveDemo.bundle_dir }}</code>
            <button @click="copy(liveDemo.bundle_dir)"><Copy :size="13" />路径</button>
          </div>
        </div>
        <div v-if="latestBundle?.bundle_dir" class="stack">
          <small :class="{ warning: latestBundle.status === 'draft' }">
            {{ latestBundle.status === 'draft' ? '意外交还已自动保留草稿数据包' : '录制数据包已落盘' }}
            · 动作 {{ latestBundle.trace_count }} · 原帧 {{ latestBundle.frames_saved }}
            <template v-if="latestBundle.limit_reached">（已触发上限）</template>
          </small>
          <div class="row">
            <code class="flex">{{ latestBundle.bundle_dir }}</code>
            <button @click="copy(latestBundle.bundle_dir)"><Copy :size="13" />复制路径</button>
          </div>
        </div>
        <template v-if="demo">
          <div class="row">
            <button @click="editor?.loadDemo(demo.sequence)">填入编排</button>
            <button @click="copy(JSON.stringify([demo.sequence], null, 2))">复制 JSON</button>
            <button @click="copy(demo.python)">复制 Python</button>
          </div>
          <code>{{ demo.macro }}</code>
        </template>
      </div>
    </details>

    <WorkflowEditor ref="editor" />

    <details class="special-fold" :open="campRecording">
      <summary>警车营地路线录制（专项）{{ campRecording ? ' · 录制中' : '' }}</summary>
      <div class="stack">
        <small>仅用于锄大地警车南门/门口起步的专项驾驶路线录制，仅记录 WASD/Space/Shift 与视角位移。</small>
        <div class="row">
          <button
            :class="{ primary: campRecording }"
            :disabled="!mine || session.recordingBusy || session.status.demo || (!campRecording && !!session.status.cloud_editor)"
            @click="recordCamp(campRecording ? 'record_save' : 'record_begin')"
          >
            {{ campRecording ? '停车并保存为当前路线' : '开始录制营地路线' }}
          </button>
        </div>
      </div>
    </details>

    <details>
      <summary>导出脱敏 Fixture</summary>
      <div class="stack">
        <small>遮挡底栏 UID 和左下聊天区。分享前请人工复核其他敏感信息。</small>
        <div class="row">
          <input class="flex" v-model="topic" aria-label="样本主题">
          <label><input type="checkbox" v-model="withOcr"> OCR</label>
          <button :disabled="!idle || busy" @click="analyze('export_fixture')">导出样本</button>
        </div>
      </div>
    </details>

    <code v-if="path">{{ path }}</code>
  </div>
</template>
