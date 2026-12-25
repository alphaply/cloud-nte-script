<script setup lang="ts">
import { computed, ref } from 'vue'
import { Copy } from 'lucide-vue-next'
import { copy, idle, mine, notice, request, session, type DemoInfo, type Shape, type Step } from './wsClient'
import WorkflowEditor from './WorkflowEditor.vue'

type Demo = { sequence: Step; python: string; macro: string; bundle?: DemoInfo }
const editor = ref<InstanceType<typeof WorkflowEditor>>()
const busy = ref(false), name = ref('draft'), demoName = ref('demo'), topic = ref('scene')
const captureFrames = ref(true), sanitize = ref(true), checkpointLabel = ref('')
const demo = ref<Demo>(), withOcr = ref(true), match = ref(true), path = ref('')
const liveDemo = computed(() => session.status.demo ? session.status.demo_info : undefined)
const latestBundle = computed(() => !session.status.demo ? (session.status.last_demo || demo.value?.bundle) : undefined)
async function analyze(type: string) {
  busy.value = true; path.value = ''
  session.hits = []
  try {
    const result = await request<{hits?:Shape[]; path?:string}>(type, {
      region: session.roi, name: name.value, topic: topic.value, with_ocr: withOcr.value, match: match.value,
    })
    session.hits = result.hits || []
    if (result.path) path.value = result.path
    notice(result.path || `识别到 ${session.hits.length} 项`)
  } catch (error) { notice(error) }
  finally { busy.value = false }
}
async function record(type: string) {
  session.recordingBusy = true
  try {
    const payload: Record<string, unknown> = { id: session.lease, name: demoName.value }
    if (type === 'demo_begin') {
      payload.capture_frames = captureFrames.value
      payload.sanitize = sanitize.value
    } else if (type === 'checkpoint') {
      payload.label = checkpointLabel.value.trim()
    }
    const result = await request<Demo|DemoInfo|string|number|{frame?:string}>(type, payload)
    if (type === 'demo_begin') {
      demo.value = undefined
      notice(captureFrames.value ? '已开始示范录制（同步保存操作前后原帧）' : '已开始示范录制')
    } else if (type === 'demo_save' && result && typeof result === 'object' && 'sequence' in result) {
      demo.value = result as Demo
      const frames = result.bundle?.frames_saved
      notice(frames != null ? `示范已保存 · ${frames} 帧原图` : '示范已保存')
    } else if (type === 'checkpoint') {
      checkpointLabel.value = ''
      notice(result && typeof result === 'object' && 'frame' in result && result.frame ? '已标记检查点并保存原帧' : '已标记检查点')
    } else if (typeof result === 'string') notice(result)
  } catch (error) { notice(error) }
  finally { session.recordingBusy = false; (document.activeElement as HTMLElement)?.blur() }
}
defineExpose({ pick: (x: number,y: number) => editor.value?.pick(x,y) })
</script>

<template>
  <div class="stack">
    <WorkflowEditor ref="editor" />
    <details :open="!mine">
      <summary>ROI / OCR · 模板实验室</summary>
      <div class="stack">
        <small>在安全观看时拖动画面框选。识别使用新游戏帧，不使用预览图。</small>
        <div class="row">
          <code class="flex">{{ session.roi ? `(${session.roi.join(', ')})` : '尚未框选' }}</code>
          <button v-if="session.roi" @click="session.roi=null; session.hits=[]">清除</button>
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
        <div v-for="(hit,i) in session.hits" :key="i" class="row hit">
          <span class="flex">{{ hit.text || `匹配 ${i+1}` }}</span><code>{{ hit.score?.toFixed(4) }}</code>
          <button :title="hit.code || '复制命中框'" @click="copy(hit.code || JSON.stringify(hit.box))"><Copy :size="13" />{{ hit.code ? '代码' : '框' }}</button>
        </div>
      </div>
    </details>
    <details :open="mine || !!latestBundle">
      <summary>示范录制{{ session.status.recording ? ' · 录制中' : '' }}</summary>
      <div class="stack">
        <small>先接管键鼠，再开始录制。启用原帧录制后，意外交还也会自动保留草稿数据包。</small>
        <input v-model="demoName" aria-label="示范名称" placeholder="示范名称" :disabled="session.status.recording">
        <div class="row">
          <label><input type="checkbox" v-model="captureFrames" :disabled="session.status.recording"> 同步保存操作前后原帧</label>
          <label><input type="checkbox" v-model="sanitize" :disabled="session.status.recording || !captureFrames"> 脱敏遮挡 UID/聊天</label>
        </div>
        <div class="row">
          <template v-if="session.status.demo">
            <input class="flex" v-model="checkpointLabel" aria-label="检查点备注" placeholder="检查点备注（可选）" :disabled="session.recordingBusy">
            <button :disabled="session.recordingBusy" @click="record('checkpoint')">标记检查点</button>
            <button class="primary" :disabled="session.recordingBusy" @click="record('demo_save')">停止并导出</button>
          </template>
          <template v-else>
            <button v-if="!session.status.recording" class="primary" :disabled="!mine || session.recordingBusy" @click="record('demo_begin')">录制示范</button>
            <button :disabled="!mine || session.recordingBusy" @click="record(session.status.recording ? 'record_save' : 'record_begin')">{{ session.status.recording ? '停车并保存为当前路线' : '录制营地路线' }}</button>
          </template>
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
    <details>
      <summary>导出脱敏 Fixture</summary>
      <div class="stack">
        <small>遮挡底栏 UID 和左下聊天区。分享前请人工复核其他敏感信息。</small>
        <div class="row">
          <input class="flex" v-model="topic" aria-label="样本主题"><label><input type="checkbox" v-model="withOcr"> OCR</label>
          <button :disabled="!idle || busy" @click="analyze('export_fixture')">导出样本</button>
        </div>
      </div>
    </details>
    <code v-if="path">{{ path }}</code>
  </div>
</template>
