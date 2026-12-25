<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, CirclePause, Trash2 } from 'lucide-vue-next'
import { idle, mine, notice, request, session, type Presets, type Step } from './wsClient'

const presets = ref<Presets>({}), name = ref(''), start = ref(1), json = ref(false)
const panel = ref<HTMLDetailsElement>()
const raw = ref(JSON.stringify([{ name: 'reload' }, { name: 'session_status' }], null, 2))
const list = computed<Step[]>(() => {
  try {
    const value = JSON.parse(raw.value)
    if (Array.isArray(value) && value.every(v => v && typeof v === 'object')) return value
  } catch { /* allow incomplete edits */ }
  return []
})
watch(() => session.connected, connected => {
  if (connected) request<Presets>('presets').then(r => presets.value = r).catch(notice)
}, { immediate: true })
async function restore() {
  try {
    const plan = await request<{ steps: Step[]; index: number }>('paused_workflow')
    replace(plan.steps); start.value = plan.index + 1
    notice('已载入中断编排，请核对现场再选择续跑位置')
  } catch (error) { notice(error) }
}
function replace(steps: Step[]) {
  raw.value = JSON.stringify(steps, null, 2)
  start.value = Math.min(start.value, Math.max(1, steps.length))
}
function choose(event: Event) {
  const target = event.target as HTMLSelectElement
  if (!target.value) return
  const [group, label] = JSON.parse(target.value)
  replace(presets.value[group][label]); start.value = 1; target.value = ''
}
function change(i: number, action: 'up'|'down'|'delete'|'pause') {
  const steps = list.value.slice()
  if (action === 'pause') steps[i] = { ...steps[i], breakpoint: !steps[i].breakpoint }
  else {
    const [item] = steps.splice(i, 1)
    if (action !== 'delete') steps.splice(i + (action === 'up' ? -1 : 1), 0, item)
  }
  replace(steps)
}
async function save() {
  try {
    presets.value = await request<Presets>('save_preset', { name: name.value, steps: list.value })
    notice('已保存到自定义预设')
  } catch (error) { notice(error) }
}
function reveal() {
  panel.value!.open = true
  void nextTick(() => panel.value?.scrollIntoView({ block: 'start' }))
}
function loadDemo(step: Step) { replace([step]); start.value = 1; reveal() }
function pick(x: number, y: number) { replace([...list.value, { type: 'click', x, y }]); reveal() }
defineExpose({ loadDemo, pick })
</script>

<template>
  <details ref="panel">
    <summary>步骤编排</summary>
    <div class="stack">
      <button v-if="session.status.paused_step != null" class="warning" @click="restore">恢复中断编排至第 {{ session.status.paused_step + 1 }} 步（不执行）</button>
      <select aria-label="动作模板" @change="choose">
        <option value="">选择分组预设…</option>
        <optgroup v-for="(group,key) in presets" :key="key" :label="`${String(key)} (${Object.keys(group).length})`">
          <option v-for="(_,label) in group" :key="label" :value="JSON.stringify([key,label])">{{ label }}</option>
        </optgroup>
      </select>
      <div class="row">
        <button :class="{selected: !json}" @click="json = false">步骤</button>
        <button :class="{selected: json}" @click="json = true">JSON</button>
        <button :disabled="mine" @click="session.picking = !session.picking">{{ session.picking ? '取消拾取' : '拾取画面坐标' }}</button>
      </div>
      <textarea v-if="json" aria-label="诊断指令" spellcheck="false" rows="9" v-model="raw" />
      <div v-else class="steps">
        <div v-for="(step,i) in list" :key="i" class="step" :class="{ chosen: i+1===start }">
          <button title="断点：在此步之前暂停" :class="{warning: step.breakpoint}" @click="change(i,'pause')"><CirclePause :size="16" /></button>
          <button class="flex" :title="JSON.stringify(step)" @click="start=i+1">{{ i+1 }}. {{ step.name || step.type }} {{ step.stage || step.key || '' }}</button>
          <button title="上移" :disabled="!i" @click="change(i,'up')"><ArrowUp :size="14" /></button>
          <button title="下移" :disabled="i===list.length-1" @click="change(i,'down')"><ArrowDown :size="14" /></button>
          <button title="移除" @click="change(i,'delete')"><Trash2 :size="14" /></button>
        </div>
        <small>点击步骤选择起点；左侧暂停图标设断点。起始步的断点会跳过。</small>
      </div>
      <span v-if="!list.length" class="error">请在 JSON 中填写非空步骤数组</span>
      <div class="row">
        <label>从第 <input type="number" min="1" :max="list.length" v-model.number="start"> 步</label>
        <button class="primary" :disabled="!idle || !list.length" @click="request('schedule', {steps:list,index:start-1}).catch(notice)">重载并执行</button>
      </div>
      <div class="row"><input class="flex" placeholder="自定义预设名称" v-model="name"><button @click="save" :disabled="!name || !list.length">保存预设</button></div>
    </div>
  </details>
</template>
