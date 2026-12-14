<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NModal, NSelect, useDialog, useMessage } from 'naive-ui'
import ModuleFilter from './ModuleFilter.vue'
import { filterModules, frequencyHint, type ModuleFrequency } from './moduleFrequency'
import { cloneData, newModuleParams, type ModuleCatalog, type ModuleDefinition, type ModuleInstance } from './plans'
import { TIMEZONE_OPTIONS } from './theme'
import type { WeekPlan } from './weekPlan'
import ModuleParameters from './ModuleParameters.vue'
import ModuleIcon from './ModuleIcon.vue'

const props = defineProps<{
  mode: 'add' | 'edit' | 'account'
  accountName: string
  week: WeekPlan
  catalog: ModuleCatalog
  targets: any
  module?: ModuleInstance
  slotName?: string
  initialKind?: string
  initialGroup?: ModuleFrequency
  previewDay?: number
  batch?: boolean
  immediate?: boolean
  saveDefault?: (kind: string, params: Record<string, any>) => Promise<void>
}>()
const emit = defineEmits<{
  close: []
  apply: [kind: string, params: Record<string, any>]
  common: [kind: string, params: Record<string, any>]
  timezone: [value: string]
}>()

const message = useMessage()
const dialog = useDialog()
const search = ref('')
const group = ref<ModuleFrequency>(props.initialGroup ?? 'all')
const zone = ref(props.week.timezone)
const zoneError = ref('')
const fieldError = ref('')
const saving = ref(false)
const selected = ref<ModuleDefinition>()
const form = ref<Record<string, any>>({})
const initialSnapshot = ref('')

const common = computed(() => props.mode === 'account')
const choices = computed(() => filterModules(
  props.catalog.modules.filter(m => !common.value || m.fields.length),
  group.value, search.value,
))

const modalTitle = computed(() => {
  if (selected.value) {
    if (common.value) return `账号常用设置 · ${selected.value.name}`
    return `设置${selected.value.name}`
  }
  return common.value ? `账号常用配置 · ${props.accountName}` : '选择模块'
})

const confirmLabel = computed(() => {
  if (props.batch) return '应用到选中日期'
  if (common.value) return props.saveDefault ? '保存为账号默认' : '应用到账号默认草稿'
  if (props.mode === 'add') return props.immediate ? '加入本次运行' : '添加到此时段'
  return props.immediate ? '应用到本次运行' : '应用到此时段'
})

const isFormDirty = computed(
  () => !!selected.value && JSON.stringify(form.value) !== initialSnapshot.value,
)

watch(
  form,
  () => {
    fieldError.value = ''
  },
  { deep: true },
)

function choose(def: ModuleDefinition) {
  fieldError.value = ''
  selected.value = def
  const initialParams =
    props.module?.params ?? props.week.module_defaults[def.kind] ?? {}
  form.value = props.mode === 'add' && !props.module
    ? newModuleParams(def.kind, initialParams)
    : cloneData(initialParams)
  if (def.kind === 'gifts') {
    form.value.gifts ??= []
    if (!props.module && (!form.value.gifts.length || form.value.auto_gift_recipients == null)) form.value.auto_gift_recipients = true
  }
  initialSnapshot.value = JSON.stringify(form.value)
  if (props.mode === 'add' && !def.fields.length) {
    emit('apply', def.kind, {})
  }
}

const initial = props.catalog.modules.find(
  m => m.kind === (props.module?.kind || props.initialKind),
)
if (initial) choose(initial)

function validateForm(def: ModuleDefinition, value: Record<string, any>): string {
  if (def.kind === 'volleyball' && [value.volleyball?.players, value.volleyball?.override_players].some(pair => pair?.length === 1)) return '请选择两名不同的球员，或清空阵容。'
  if (def.kind === 'gifts') {
    const gifts = Array.isArray(value.gifts) ? value.gifts : []
    if (gifts.some((g: { character?: string }) => !String(g.character || '').trim())) {
      return '请填写每条赠礼目标的角色名称，或移除空白行。'
    }
    const totals = new Map<string, number>()
    let total = 0
    for (const gift of gifts) {
      if (!Number.isInteger(gift.count) || gift.count < 1) return '请填写赠送份数。'
      const name = gift.character.trim()
      const count = (totals.get(name) || 0) + gift.count
      if (count > 3) return `${name} 每天最多赠送 3 份。`
      totals.set(name, count)
      total += gift.count
    }
    if (total > 10) return '每天最多赠送 10 份，请减少优先赠送份数。'
  }
  if (def.kind === 'stamina') {
    if (value.stamina_budget == null || value.stamina_reserve == null) return '请填写体力上限和保留量。'
    if (value.default_targets?.some((t: { runs?: number }) => !t.runs)) return '请填写每个关卡的领奖份数。'
    if (
      value.clear_remaining &&
      value.remaining_target &&
      !String(value.remaining_target.target_name || '').trim()
    ) {
      return '开启“单独指定剩余体力目标”时，请先选择目标副本。'
    }
  }
  if (def.kind === 'city_vitality' && !String(value.city?.stage_name || '').trim()) {
    return '请填写关卡名称（例如 1-1）。'
  }
  return ''
}

async function apply(asDefault = false) {
  if (!selected.value || saving.value) return
  const err = validateForm(selected.value, form.value)
  if (err) {
    fieldError.value = err
    return
  }
  fieldError.value = ''
  if (asDefault || common.value) {
    const params = cloneData(form.value)
    if (!common.value && selected.value.kind === 'volleyball') {
      params.volleyball.players = cloneData(props.week.module_defaults.volleyball?.volleyball?.players ?? [])
    }
    if (selected.value.kind === 'volleyball') params.volleyball.override_players = []
    if (props.saveDefault) {
      saving.value = true
      try {
        await props.saveDefault(selected.value.kind, params)
      } catch (error) {
        fieldError.value = (error as Error).message
        return
      } finally {
        saving.value = false
      }
    } else {
      emit('common', selected.value.kind, params)
    }
    initialSnapshot.value = JSON.stringify(form.value)
    if (common.value) selected.value = undefined
  } else {
    emit('apply', selected.value.kind, cloneData(form.value))
  }
}

function applyZone() {
  try {
    new Intl.DateTimeFormat('zh-CN', { timeZone: zone.value }).format()
  } catch {
    zoneError.value = '请输入有效的 IANA 时区，例如 Asia/Shanghai'
    return
  }
  zoneError.value = ''
  emit('timezone', zone.value)
  message.success(`时区已更新为 ${zone.value}，保存周计划后生效`)
}

function backToCatalog() {
  if (isFormDirty.value) {
    dialog.warning({
      title: '放弃未保存的模块参数',
      content: '返回模块列表将丢弃当前所做的更改，是否继续？',
      positiveText: '放弃并返回',
      negativeText: '继续编辑',
      onPositiveClick: () => {
        fieldError.value = ''
        selected.value = undefined
      },
    })
    return
  }
  fieldError.value = ''
  selected.value = undefined
}

function requestClose() {
  if (saving.value) return
  if (isFormDirty.value) {
    dialog.warning({
      title: '关闭前确认',
      content: '关闭后将丢弃这次修改的模块参数。',
      positiveText: '放弃修改',
      negativeText: '继续编辑',
      onPositiveClick: () => emit('close'),
    })
    return
  }
  emit('close')
}
</script>

<template>
  <NModal
    :show="true"
    preset="card"
    class="module-settings-modal"
    :class="{ 'stamina-modal': selected?.kind === 'stamina' }"
    closable
    :mask-closable="true"
    :close-on-esc="true"
    @update:show="v => { if (!v) requestClose() }"
  >
    <template #header>
      <span class="module-heading"><ModuleIcon v-if="selected" :kind="selected.kind" />{{ modalTitle }}</span>
    </template>
    <div class="modal-scroll-body">
      <div class="module-context">
        <span>{{ accountName }}</span>
        <span v-if="slotName"> / {{ slotName }}</span>
        <span class="context-pill">{{ batch ? '跨天设置' : common ? '账号默认' : immediate ? '本次运行' : '当前时段' }}</span>
      </div>

      <template v-if="!selected">
        <template v-if="common">
          <div v-if="!saveDefault" class="zone-field">
            <label>账号时区</label>
            <div class="zone-row">
              <NSelect
                v-model:value="zone"
                filterable
                tag
                :options="TIMEZONE_OPTIONS"
                aria-label="账号时区"
                @update:value="zoneError = ''"
              />
              <NButton :disabled="zone === week.timezone" @click="applyZone">应用</NButton>
            </div>
            <NAlert v-if="zoneError" type="error" :show-icon="true" style="margin-top: 8px">
              {{ zoneError }}
            </NAlert>
          </div>
          <p class="common-note">新增模块会使用此账号的默认参数。已有时段可在每周计划里单独编辑。</p>
        </template>

        <ModuleFilter v-model:group="group" v-model:search="search"/>
        <div class="module-catalog">
          <button
            v-for="def in choices"
            :key="def.kind"
            type="button"
            :disabled="immediate && def.available === false"
            :aria-label="(common ? '配置' : '选择') + def.name"
            @click="choose(def)"
          >
            <span class="choice-top">
              <strong class="module-heading"><ModuleIcon :kind="def.kind" />{{ def.name }}</strong>
              <span class="choice-action">{{ common ? '编辑默认值' : def.fields.length ? '配置' : '添加' }} ›</span>
            </span>
            <span>{{ frequencyHint(def.kind, group) || def.help?.summary }}</span>
            <small>{{ def.notice || def.requirement }}</small>
          </button>
          <p v-if="!choices.length" class="common-note">没有匹配的模块</p>
        </div>
      </template>

      <template v-else>
        <NButton v-if="common" text size="small" :disabled="saving" style="margin-bottom: 10px" @click="backToCatalog">
          ← 返回账号常用配置
        </NButton>

        <NAlert v-if="fieldError" type="error" :show-icon="true" style="margin-bottom: 14px">
          {{ fieldError }}
        </NAlert>

        <div v-if="!['stamina', 'gifts'].includes(selected.kind)" class="module-instructions">
          <strong>{{ selected.help?.summary }}</strong>
          <p>{{ selected.requirement }}</p>
          <details v-if="selected.help?.description">
            <summary>运行说明</summary>
            <p>{{ selected.help.description }}</p>
          </details>
        </div>

        <fieldset v-if="selected.fields.length" class="parameter-fields" :disabled="saving">
          <ModuleParameters v-model="form" :kind="selected.kind" :catalog="targets" :account-defaults="common"
                            :preview-day="previewDay" :weekly-focus="group === 'weekly' || /周本|巡礼/.test(search)" />
        </fieldset>
      </template>
    </div>

    <template #footer>
      <div class="modal-footer-bar">
        <div class="footer-left">
          <NButton
            v-if="selected && !batch && !immediate && !common && selected.fields.length"
            text
            size="small"
            @click="apply(true)"
          >
            同时存为账号常用默认
          </NButton>
        </div>
        <div class="footer-right">
          <template v-if="selected">
            <NButton :disabled="saving" @click="requestClose">取消</NButton>
            <NButton type="primary" :loading="saving" @click="apply(false)">{{ confirmLabel }}</NButton>
          </template>
          <NButton v-else @click="requestClose">完成</NButton>
        </div>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.modal-scroll-body {
  max-height: min(68dvh, 580px);
  overflow-y: auto;
  padding-right: 4px;
}

.module-context {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--muted);
  font-size: 12.5px;
  margin-bottom: 14px;
}

.context-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  border: 1px solid var(--accent-border);
}

.common-note,
.module-catalog small {
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.common-note {
  margin: 12px 0;
}

.module-catalog {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr));
  gap: 10px;
  margin-top: 14px;
}

.module-catalog button {
  display: grid;
  align-content: start;
  gap: 5px;
  text-align: left;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  color: var(--text-secondary);
  padding: 13px 15px;
  font: inherit;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.parameter-fields {
  border: 0;
  min-width: 0;
  margin: 0;
  padding: 0;
}

.module-catalog button:hover:not(:disabled),
.module-catalog button:focus-visible:not(:disabled) {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  outline: none;
}

.module-catalog button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.choice-top,
.zone-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.choice-top strong,
.module-instructions strong {
  color: var(--text);
}

.module-heading {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.choice-action {
  flex: none;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

.module-instructions {
  padding: 12px 14px;
  border-left: 3px solid var(--accent);
  border-radius: 0 8px 8px 0;
  background: var(--accent-soft);
}

.module-instructions p,
.module-instructions summary {
  font-size: 12.5px;
  line-height: 1.65;
  margin: 4px 0;
  color: var(--text-secondary);
}

.module-instructions summary {
  cursor: pointer;
}

.zone-field {
  margin-bottom: 14px;
}

.zone-field label {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 7px;
}

.zone-row .n-select {
  min-width: 0;
  flex: 1;
}

.modal-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.footer-left,
.footer-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.footer-right {
  margin-left: auto;
}
</style>

<style>
.module-settings-modal.n-card {
  width: min(680px, 94vw);
}
.module-settings-modal.stamina-modal.n-card { width:min(980px, 96vw); }

@media (max-width: 640px) {
  .module-settings-modal.n-card {
    width: 96vw;
    max-width: 96vw;
    margin: 8px auto;
  }

  .module-settings-modal .modal-scroll-body {
    max-height: calc(100dvh - 230px);
  }
  .module-settings-modal.n-card > .n-card__content,
  .module-settings-modal.n-card > .n-card__footer { padding-inline:14px; }
}
</style>
