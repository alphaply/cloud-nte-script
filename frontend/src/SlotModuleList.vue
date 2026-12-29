<script setup lang="ts">
import ModuleExpiry from './ModuleExpiry.vue'
import { computed, ref } from 'vue'
import { NButton, NTag, useMessage } from 'naive-ui'
import ModuleFilter from './ModuleFilter.vue'
import { gameWeekday } from './weekModules'
import { filterModules, frequencyHint, type ModuleFrequency } from './moduleFrequency'
import { cloneData, instanceId, type ModuleCatalog, type ModuleDefinition, type ModuleInstance } from './plans'
import { moduleSummary, type WeekPlan, type WeekSlot } from './weekPlan'
import WeekModules from './WeekModules.vue'
import ModuleIcon from './ModuleIcon.vue'

const props = defineProps<{
  slot: WeekSlot
  week: WeekPlan
  catalog: ModuleCatalog
  targets: any
  accountName: string
}>()
const emit = defineEmits<{ common: [kind: string, params: Record<string, any>] }>()
const message = useMessage()

const modal = ref<{ mode: 'add' | 'edit'; def?: ModuleDefinition; module?: ModuleInstance } | null>(null)
const candidateSearch = ref('')
const group = ref<ModuleFrequency>('all')
const dragId = ref<string | null>(null)
const dragOverId = ref<string | null>(null)

const defs = computed(() =>
  Object.fromEntries(props.catalog.modules.map(item => [item.kind, item])),
)
const configured = computed(() => props.slot.modules.filter(m => m.enabled))
const configuredKinds = computed(() => new Set(configured.value.map(m => m.kind)))

const allCandidates = computed(() =>
  props.catalog.modules.filter(def => !configuredKinds.value.has(def.kind)),
)
const filteredCandidates = computed(() => filterModules(allCandidates.value, group.value, candidateSearch.value))

function syncConfiguredOrder(nextConfigured: ModuleInstance[]) {
  // Keep disabled entries in place too. The server checks cloud_check order even when disabled.
  const ordered = [...nextConfigured.filter(m => m.kind === 'cloud_check'), ...nextConfigured.filter(m => m.kind !== 'cloud_check')]
  let index = 0
  props.slot.modules = props.slot.modules.map(m => m.enabled ? ordered[index++] : m)
}

function defaultParamsFor(def: ModuleDefinition): Record<string, any> {
  const existing = props.slot.modules.find(m => m.kind === def.kind)
  return cloneData(existing?.params ?? props.week.module_defaults[def.kind] ?? {})
}

function addConfiguredModule(def: ModuleDefinition, params: Record<string, any>) {
  const previous = props.slot.modules.find(m => m.kind === def.kind && !m.enabled)
  if (previous) {
    previous.enabled = true
    previous.params = cloneData(params)
    return true
  }
  if (props.slot.modules.length >= 50) {
    message.warning('每个时段最多配置 50 项模块')
    return false
  }
  const item: ModuleInstance = {
    id: instanceId(),
    kind: def.kind,
    enabled: true,
    params: cloneData(params),
  }
  if (def.kind === 'cloud_check') props.slot.modules.unshift(item)
  else props.slot.modules.push(item)
  return true
}

function startAdd(def: ModuleDefinition) {
  if (def.available === false) return
  if (def.fields.length === 0) {
    addConfiguredModule(def, defaultParamsFor(def))
    return
  }
  modal.value = { mode: 'add', def }
}

function startEdit(module: ModuleInstance) {
  const def = defs.value[module.kind]
  modal.value = { mode: 'edit', def, module }
}

function removeConfigured(module: ModuleInstance) {
  props.slot.modules = props.slot.modules.filter(item => item.id !== module.id)
}

function canMove(module: ModuleInstance, offset: number): boolean {
  const list = configured.value
  const idx = list.indexOf(module)
  const nextIdx = idx + offset
  if (idx < 0 || nextIdx < 0 || nextIdx >= list.length) return false
  const neighbor = list[nextIdx]!
  if (module.kind === 'cloud_check' || neighbor.kind === 'cloud_check') return false
  return true
}

function moveConfigured(module: ModuleInstance, offset: number) {
  if (!canMove(module, offset)) return
  const list = [...configured.value]
  const idx = list.indexOf(module)
  const nextIdx = idx + offset
  ;[list[idx], list[nextIdx]] = [list[nextIdx]!, list[idx]!]
  syncConfiguredOrder(list)
}

function onDragStart(module: ModuleInstance, event: DragEvent) {
  const target = event.target as HTMLElement | null
  if (target?.closest('button')) {
    event.preventDefault()
    return
  }
  dragId.value = module.id
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', module.id)
  }
}

function onDragOver(module: ModuleInstance, event: DragEvent) {
  if (!dragId.value || dragId.value === module.id) return
  event.preventDefault()
  dragOverId.value = module.id
}

function onDrop(target: ModuleInstance, event: DragEvent) {
  event.preventDefault()
  const sourceId = dragId.value
  dragId.value = null
  dragOverId.value = null
  if (!sourceId || sourceId === target.id) return
  const list = [...configured.value]
  const fromIdx = list.findIndex(m => m.id === sourceId)
  const toIdx = list.findIndex(m => m.id === target.id)
  if (fromIdx < 0 || toIdx < 0) return
  const [moved] = list.splice(fromIdx, 1)
  list.splice(toIdx, 0, moved!)
  syncConfiguredOrder(list)
}

function onDragEnd() {
  dragId.value = null
  dragOverId.value = null
}

function handleModalApply(kind: string, params: Record<string, any>) {
  const current = modal.value
  if (!current) return
  if (current.mode === 'add' && current.def) {
    addConfiguredModule(current.def, params)
  } else if (current.mode === 'edit' && current.module) {
    const saved = props.slot.modules.find(m => m.id === current.module!.id)
    if (saved) saved.params = cloneData(params)
  }
  modal.value = null
}
</script>

<template>
  <div class="slot-orchestrator">
    <section class="orchestrator-col configured-column" aria-label="已配置模块执行顺序">
      <header class="col-header">
        <div class="col-title">
          <h4>已配置模块</h4>
          <NTag size="small" :bordered="false">{{ configured.length }} 项</NTag>
        </div>
        <span class="col-subtitle">拖拽左侧手柄调整执行顺序</span>
      </header>

      <div v-if="!configured.length" class="col-empty">
        <strong>当前时段还没有模块</strong>
        <p>请从右侧「待选模块」点击「＋ 添加」来安排执行步骤。</p>
      </div>

      <ol v-else class="configured-list">
        <li
          v-for="(module, index) in configured"
          :key="module.id"
          class="configured-row"
          :class="{
            unavailable: defs[module.kind]?.available === false,
            dragging: dragId === module.id,
            'drag-over': dragOverId === module.id && dragId !== module.id,
          }"
          draggable="true"
          @dragstart="onDragStart(module, $event)"
          @dragover="onDragOver(module, $event)"
          @drop="onDrop(module, $event)"
          @dragend="onDragEnd"
        >
          <span class="drag-handle" title="拖拽调整顺序" aria-hidden="true">⋮⋮</span>
          <span class="order-num" :aria-label="`第 ${index + 1} 项`">{{ index + 1 }}</span>
          <ModuleIcon :kind="module.kind" />
          <div class="configured-main">
            <div class="configured-title">
              <b>{{ defs[module.kind]?.name || module.kind }}<ModuleExpiry :module="defs[module.kind]"/></b>
              <span v-if="module.kind === 'cloud_check'" class="pin-hint">优先于游戏内模块</span>
            </div>
            <p class="configured-summary">{{ moduleSummary(module, defs[module.kind]) }}</p>
          </div>

          <div class="configured-actions">
            <NButton
              class="touch-order-btn"
              size="tiny"
              quaternary
              :disabled="!canMove(module, -1)"
              :aria-label="`上移 ${defs[module.kind]?.name || module.kind}`"
              :title="module.kind === 'cloud_check' ? '云游戏检查需固定在最前' : '上移一位'"
              @click="moveConfigured(module, -1)"
            >
              ↑
            </NButton>
            <NButton
              class="touch-order-btn"
              size="tiny"
              quaternary
              :disabled="!canMove(module, 1)"
              :aria-label="`下移 ${defs[module.kind]?.name || module.kind}`"
              :title="module.kind === 'cloud_check' ? '云游戏检查需固定在最前' : '下移一位'"
              @click="moveConfigured(module, 1)"
            >
              ↓
            </NButton>
            <NButton
              v-if="defs[module.kind]?.fields.length"
              size="tiny"
              secondary
              :disabled="defs[module.kind]?.available === false"
              @click="startEdit(module)"
            >
              设置
            </NButton>
            <NButton
              size="tiny"
              quaternary
              type="error"
              :aria-label="`移除 ${defs[module.kind]?.name || module.kind}`"
              @click="removeConfigured(module)"
            >
              移除
            </NButton>
          </div>
        </li>
      </ol>
    </section>

    <aside class="orchestrator-col candidate-column" aria-label="待选模块">
      <header class="col-header candidate-header">
        <div class="col-title">
          <h4>待选模块</h4>
          <NTag size="small" :bordered="false">{{ allCandidates.length }} 项</NTag>
        </div>
        <ModuleFilter v-model:group="group" v-model:search="candidateSearch"/>
      </header>

      <div v-if="!allCandidates.length" class="col-empty quiet">
        <strong>全部模块均已配置</strong>
        <p>所有可用模块都已在左侧编排，如需移除某项请点击对应行的「移除」。</p>
      </div>

      <div v-else-if="!filteredCandidates.length" class="col-empty quiet">
        <strong>无匹配结果</strong>
        <p>{{ candidateSearch.trim() ? '没有匹配的待选模块' : '此分类的模块均已添加' }}</p>
      </div>

      <ul v-else class="candidate-list">
        <li
          v-for="def in filteredCandidates"
          :key="def.kind"
          class="candidate-row"
          :class="{ unavailable: def.available === false }"
        >
          <ModuleIcon :kind="def.kind" />
          <div class="candidate-info">
            <div class="candidate-title">
              <strong>{{ def.name }}<ModuleExpiry :module="def"/></strong>
            </div>
            <small>{{ frequencyHint(def.kind, group) || def.help?.summary || def.notice || def.requirement }}</small>
          </div>
          <NButton
            size="small"
            secondary
            type="primary"
            :disabled="def.available === false"
            :aria-label="`添加 ${def.name}`"
            @click="startAdd(def)"
          >
            ＋ 添加
          </NButton>
        </li>
      </ul>
    </aside>
  </div>

  <WeekModules
    v-if="modal"
    :mode="modal.mode"
    :module="modal.module ?? slot.modules.find(m => m.kind === modal?.def?.kind && !m.enabled)"
    :initial-kind="modal.def?.kind"
    :slot-name="slot.name"
    :modules="slot.modules"
    :timeout-seconds="slot.timeout_seconds"
    :initial-group="/周本|巡礼/.test(candidateSearch) ? 'weekly' : group"
    :preview-day="gameWeekday(slot)"
    :account-name="accountName"
    :week="week"
    :catalog="catalog"
    :targets="targets"
    @apply="handleModalApply"
    @common="(kind, params) => emit('common', kind, params)"
    @close="modal = null"
  />
</template>

<style scoped>
.slot-orchestrator {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(270px, 1fr);
  gap: 16px;
  padding: 16px 20px 20px;
  align-items: start;
}

.orchestrator-col {
  min-width: 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-muted);
  display: grid;
  gap: 10px;
  padding: 14px;
}

.candidate-column {
  background: var(--surface-muted);
}

.col-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.candidate-header {
  display: grid;
  gap: 10px;
}

.col-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.col-title h4 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.col-subtitle {
  font-size: 11.5px;
  color: var(--muted);
}

.col-empty {
  padding: 28px 16px;
  border: 1px dashed var(--border-strong);
  border-radius: 8px;
  background: var(--surface);
  text-align: center;
  display: grid;
  gap: 4px;
}

.col-empty strong {
  font-size: 13px;
  color: var(--text);
}

.col-empty p {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
}

.configured-list,
.candidate-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.configured-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent-border);
  border-radius: 8px;
  background: var(--surface);
  transition: border-color 0.14s ease, opacity 0.14s ease, transform 0.14s ease;
}

.configured-row:hover {
  border-color: var(--border-strong);
  border-left-color: var(--accent);
}

.configured-row.dragging {
  opacity: 0.45;
}

.configured-row.drag-over {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-focus-ring);
}

.drag-handle {
  color: var(--muted);
  font-size: 13px;
  letter-spacing: -1px;
  cursor: grab;
  user-select: none;
  padding: 2px 3px;
  flex-shrink: 0;
}

.drag-handle:active {
  cursor: grabbing;
}

.order-num {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent);
  border: 1px solid var(--accent-border);
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}

.configured-main {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 2px;
}

.configured-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.configured-title b {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text);
}

.pin-hint {
  font-size: 11px;
  color: var(--muted);
}

.configured-summary {
  margin: 0;
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.configured-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.touch-order-btn {
  display: none;
}

.candidate-list {
  max-height: 460px;
  overflow-y: auto;
  padding-right: 2px;
}

.candidate-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
}

.candidate-row:hover:not(.unavailable) {
  border-color: var(--border-strong);
}

.configured-row.unavailable .configured-main,
.candidate-row.unavailable {
  opacity: 0.6;
}

.candidate-info {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 3px;
}

.candidate-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.candidate-title strong {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.config-tag,
.direct-tag {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 4px;
  color: var(--muted);
  background: var(--surface-muted);
  border: 1px solid var(--border);
}

.candidate-info small {
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

@media (max-width: 900px) {
  .slot-orchestrator {
    grid-template-columns: 1fr;
    padding: 12px;
  }

  .candidate-list {
    max-height: none;
  }
}

@media (max-width: 700px), (hover: none) {
  .touch-order-btn {
    display: inline-flex;
  }
}

@media (max-width: 600px) {
  .configured-row {
    flex-wrap: wrap;
    gap: 7px;
  }

  .configured-actions {
    width: 100%;
    justify-content: flex-end;
    padding-top: 6px;
    border-top: 1px dashed var(--border);
  }
}
</style>
