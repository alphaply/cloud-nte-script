<script setup lang="ts">
import ModuleExpiry from './ModuleExpiry.vue'
import { computed, ref, watch } from 'vue'
import { NButton, NModal, NSelect, useDialog } from 'naive-ui'
import ModuleFilter from './ModuleFilter.vue'
import ModuleIcon from './ModuleIcon.vue'
import WeekModules from './WeekModules.vue'
import { filterModules, frequencyHint, type ModuleFrequency } from './moduleFrequency'
import { cloneData, newModuleParams, type ModuleCatalog, type ModuleInstance } from './plans'
import { dayLabels } from './schedule'
import { moduleSummary, type WeekPlan, type WeekSlot } from './weekPlan'
import { gameWeekday, inspectDay, mergeWeekModule, moduleDays } from './weekModules'

const props = defineProps<{ week: WeekPlan; catalog: ModuleCatalog; targets: any; accountName: string }>()
const emit = defineEmits<{ close: []; apply: [slots: WeekSlot[]] }>()
const dialog = useDialog()
const group = ref<ModuleFrequency>('weekly')
const search = ref('')
const kind = ref('pearls')
const selected = computed(() => props.catalog.modules.find(m => m.kind === kind.value)!)
const choices = computed(() => filterModules(props.catalog.modules, group.value, search.value))
const slots = ref(props.week.slots)
const days = ref(moduleDays(slots.value, kind.value))
const shared = ref<ModuleInstance['params']>()
const editing = ref(false)
const rows = computed(() => days.value.map(d => inspectDay(slots.value, kind.value, d, !!shared.value)))
const affected = computed(() => rows.value.filter(r => r.changed))
const blocked = computed(() => rows.value.some(r => r.error))
const draftChanged = computed(() => slots.value !== props.week.slots || affected.value.length > 0 || blocked.value)
const enabled = computed(() => rows.value.filter(r => r.day.selected && !r.day.locked))
const source = computed(() => enabled.value.find(r => r.item))
const initial = computed<ModuleInstance>(() => ({
  kind: kind.value, enabled: true, id: 'batch',
  params: shared.value ?? source.value?.item?.params ?? newModuleParams(kind.value, props.week.module_defaults[kind.value]),
}))
const presets = [
  { name: '每天', values: [1,2,3,4,5,6,7] },
  { name: '每周一次', values: [6] },
  { name: '每周两次', values: [3,6] },
  { name: '不安排', values: [] },
]
function schedule(values: number[]) {
  for (const d of days.value) if (!d.locked) d.selected = values.includes(d.day)
}
function caption(slot: WeekSlot) {
  return (slot.automatic ? slot.time : '手动') + ' · ' + slot.name
}
function count(key: string) {
  return key === kind.value ? days.value.filter(d => d.selected).length
    : moduleDays(slots.value, key).filter(d => d.selected).length
}
function stage() {
  if (selected.value.available !== false && affected.value.length) {
    slots.value = mergeWeekModule({ ...props.week, slots: slots.value }, kind.value, days.value, shared.value)
  }
}
function choose(key: string) {
  if (key === kind.value || blocked.value) return
  stage()
  kind.value = key
  shared.value = undefined
  days.value = moduleDays(slots.value, key)
}
watch(choices, () => {
  if (!choices.value.some(def => def.kind === kind.value)) {
    const first = choices.value.find(def => def.available !== false)
    if (first) choose(first.kind)
  }
})
function applyParams(_: string, params: ModuleInstance['params']) {
  shared.value = cloneData(params)
  editing.value = false
}
function apply() {
  if (blocked.value) return
  stage()
  emit('apply', slots.value)
}
function close() {
  if (!draftChanged.value) return emit('close')
  dialog.warning({ title: '放弃跨天修改？', content: '周计划草稿会保留打开此窗口前的内容。',
    positiveText: '放弃修改', negativeText: '继续编辑', onPositiveClick: () => emit('close') })
}
</script>

<template>
  <NModal :show="true" preset="card" class="module-week-modal" title="按模块排一周" :auto-focus="false"
          :close-on-esc="!editing" @update:show="v => { if (!v) close() }">
    <div class="batch-grid">
      <aside>
        <ModuleFilter v-model:group="group" v-model:search="search" hide-all/>
        <div class="batch-list">
          <button v-for="def in choices" :key="def.kind" type="button"
                  :aria-pressed="kind === def.kind" :disabled="blocked || def.available === false" @click="choose(def.kind)">
            <ModuleIcon :kind="def.kind"/><span>{{ def.name }}<ModuleExpiry :module="def"/><small v-if="frequencyHint(def.kind, group)">{{ frequencyHint(def.kind, group) }}</small></span>
            <small>{{ count(def.kind) ? count(def.kind) + ' 天' : '未安排' }}</small>
          </button>
          <p v-if="!choices.length">没有匹配的模块</p>
        </div>
        <NSelect class="batch-picker" :value="kind" :disabled="blocked" aria-label="选择要安排的模块"
                 :options="choices.map(d => ({value:d.kind, label:d.name + ' · ' + count(d.kind) + ' 天', disabled:d.available === false}))"
                 @update:value="choose"/>
      </aside>
      <section v-if="selected.available !== false">
        <div class="batch-heading">
          <ModuleIcon :kind="kind"/><b>{{ selected.name }}<ModuleExpiry :module="selected"/></b>
          <span>{{ count(kind) }} 天 / 周</span>
          <NButton v-if="selected.fields.length" size="small" type="primary" secondary
                   :disabled="!enabled.length || blocked" @click="editing = true">
            {{ kind === 'stamina' ? '配置关卡' : '统一设置' }}
          </NButton>
        </div>
        <p>{{ frequencyHint(kind, group) || selected.help?.summary }} · {{ accountName }} · {{ week.timezone }}</p>
        <div class="batch-presets">
          <NButton v-for="preset in presets" :key="preset.name" size="small"
                   :title="preset.values.map(d => dayLabels[d-1]).join('、')" @click="schedule(preset.values)">
            {{ preset.name }}
          </NButton>
        </div>
        <div class="batch-days" role="group" aria-label="自选执行星期">
          <button v-for="d in days" :key="d.day" type="button" :disabled="d.locked"
                  :aria-pressed="d.selected" @click="d.selected = !d.selected">{{ dayLabels[d.day-1] }}</button>
        </div>
        <div v-if="selected.fields.length && enabled.length" class="batch-params">
          <span v-if="shared">选中日期将统一使用 {{ moduleSummary(initial, selected) }}</span>
          <span v-else-if="kind === 'volleyball'">新增排球默认打完周常联赛。已有和恢复的排球保留原设置。</span>
          <span v-else>保留原参数。新增项使用账号默认，恢复项使用原设置。</span>
          <NButton v-if="shared" text size="small" type="primary" @click="shared = undefined">撤销统一设置</NButton>
        </div>
        <div class="batch-rows">
          <div v-for="row in rows" :key="row.day.day" class="batch-row" :class="{ changing:row.changed }">
            <span>{{ dayLabels[row.day.day-1] }}</span>
            <NSelect v-if="row.day.selected && !row.current && row.options.length > 1"
                     v-model:value="row.day.slotId" size="small" :aria-label="dayLabels[row.day.day-1] + '目标时段'"
                     placeholder="选择时段" :options="row.options.map((s,i)=>({label:(i+1)+' · '+caption(s),value:s.id}))"/>
            <span v-else class="batch-slot">{{ row.day.locked ? '请逐日编辑' : row.slot ? caption(row.slot) : '—' }}
              <small v-if="row.slot && gameWeekday(row.slot)!==row.day.day">游戏{{ dayLabels[gameWeekday(row.slot)-1] }}</small>
            </span>
            <span :class="{ issue:row.error }">{{ row.error || row.action }}</span>
          </div>
        </div>
        <p>只处理启用的时段。新时段默认手动执行，移出最后一项会关闭该时段的定时。</p>
      </section>
    </div>
    <template #footer>
      <div class="batch-footer">
        <small>{{ blocked ? '请先选择目标时段，或取消对应日期' : '可连续调整多个模块，保存周计划后生效' }}</small>
        <NButton @click="close">取消</NButton>
        <NButton type="primary" :disabled="blocked || !draftChanged" @click="apply">应用到周计划</NButton>
      </div>
    </template>
  </NModal>
  <WeekModules v-if="editing" mode="edit" batch :module="initial" :week="week" :targets="targets" :catalog="catalog"
    :account-name="accountName" :initial-group="/周本|巡礼/.test(search) ? 'weekly' : group" :preview-day="enabled[0]?.slot ? gameWeekday(enabled[0].slot) : enabled[0]?.day.day"
    :slot-name="'统一修改 ' + enabled.length + ' 天 · ' + (source ? '以'+ dayLabels[source.day.day-1]+'配置为基础' : '以账号默认为基础')"
    @apply="applyParams" @close="editing=false"/>
</template>

<style>
.module-week-modal.n-card { width:min(960px,96vw); }
.module-week-modal .n-card__content { max-height:calc(100dvh - 190px); overflow:auto; }
@media(max-width:680px) {
  .module-week-modal.n-card > .n-card__content,.module-week-modal.n-card > .n-card__footer { padding-inline:14px; }
  .module-week-modal.n-card > .n-card__content { max-height:calc(100dvh - 208px); }
}
</style>
<style scoped>
.batch-grid { display:grid; grid-template-columns:minmax(230px, 32%) minmax(0, 1fr); gap:22px; color:var(--text); }
section,aside,.batch-list { display:grid; align-content:start; gap:12px; min-width:0; }
p,small,.batch-params { font-size:12px; margin:0; line-height:1.6; color:var(--muted); }
.batch-list { gap:4px; max-height:430px; overflow-y:auto; }
.batch-list button,.batch-days button { display:flex; align-items:center; gap:9px; font:inherit; padding:9px; background:var(--surface); border:1px solid var(--border); color:var(--text); border-radius:9px; cursor:pointer; }
button:disabled { opacity:.55; cursor:default; }
button[aria-pressed=true],button:not(:disabled):hover { color:var(--accent); border-color:var(--accent-border); background:var(--accent-soft); }
.batch-list span:not(.module-icon) { text-align:left; flex:1; }
.batch-list small,.batch-slot small { display:block; }
.batch-picker { display:none; }
.batch-heading,.batch-presets,.batch-footer { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.batch-heading span:not(.module-icon),.batch-footer small { margin-right:auto; }
.batch-heading b { font-size:16px; }
.batch-days { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); gap:5px; }
.batch-days button { padding:9px 0; justify-content:center; font-size:13px; }
.batch-days button[aria-pressed=true] { background:var(--accent); border-color:var(--accent); color:var(--surface); }
.batch-params { border-radius:8px; padding:8px 10px; background:var(--surface-muted); }
.batch-row { display:grid; grid-template-columns:auto minmax(0,1fr) auto; align-items:center; gap:12px; border-bottom:1px solid var(--border); padding:8px 0; font-size:13px; color:var(--muted); }
.batch-row.changing { color:var(--accent); }
.batch-row .issue { color:var(--warning-text); }
.batch-slot { overflow-wrap:anywhere; }
@media(max-width:680px) {
  .batch-grid { grid-template-columns:minmax(0,1fr); gap:14px; }
  .batch-list { display:none; }
  .batch-picker { display:flex; }
  .batch-presets { display:grid; grid-template-columns:1fr 1fr; }
  .batch-footer { justify-content:flex-end; }
  .batch-footer small { width:100%; }
  .batch-row { font-size:12px; gap:7px; }
  .batch-row > span:last-child { max-width:86px; }
  .batch-days button { min-height:42px; font-size:12px; }
}
</style>
