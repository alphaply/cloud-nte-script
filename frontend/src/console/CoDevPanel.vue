<script setup lang="ts">
import { ref } from 'vue'
import { Copy } from 'lucide-vue-next'
import { copy, idle, mine, notice, request, session, type Shape, type Step } from './wsClient'
import WorkflowEditor from './WorkflowEditor.vue'

type Demo = { sequence: Step; python: string; macro: string }
const editor = ref<InstanceType<typeof WorkflowEditor>>()
const busy = ref(false), name = ref('draft'), demoName = ref('demo'), topic = ref('scene')
const demo = ref<Demo>(), withOcr = ref(true), match = ref(true), path = ref('')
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
    const result = await request<Demo|string|number>(type, { id: session.lease, name: demoName.value })
    if (type === 'demo_save' && typeof result === 'object') { demo.value = result; notice('示范已保存') }
    else if (type === 'checkpoint') notice('已标记检查点')
    else if (typeof result === 'string') notice(result)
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
    <details :open="mine">
      <summary>示范录制{{ session.status.recording ? ' · 录制中' : '' }}</summary>
      <div class="stack">
        <small>先接管键鼠，再开始录制。松开按键后保存；交还控制会放弃未保存的录制。</small>
        <input v-model="demoName" aria-label="示范名称" placeholder="示范名称" :disabled="session.status.recording">
        <div class="row">
          <template v-if="session.status.demo">
            <button :disabled="session.recordingBusy" @click="record('checkpoint')">标记检查点</button>
            <button class="primary" :disabled="session.recordingBusy" @click="record('demo_save')">停止并导出</button>
          </template>
          <template v-else>
            <button v-if="!session.status.recording" class="primary" :disabled="!mine || session.recordingBusy" @click="record('demo_begin')">录制示范</button>
            <button :disabled="!mine || session.recordingBusy" @click="record(session.status.recording ? 'record_save' : 'record_begin')">{{ session.status.recording ? '停车并保存为当前路线' : '录制营地路线' }}</button>
          </template>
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
