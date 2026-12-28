<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NModal, NSelect } from 'naive-ui'
import { Sparkles } from 'lucide-vue-next'
import { api, shareId } from './api'
import { dayLabels } from './schedule'
import ModuleIcon from './ModuleIcon.vue'
import type { ModuleCatalog, ModuleInstance } from './plans'
import { moduleSummary, weekdayIn, type WeekPlan, type WeekSlot } from './weekPlan'
import { presetAvailable, type PresetsView, type PresetTarget } from './playerCatalog'
import { presetChoices, presetDraft, type PresetChoice } from './weeklyPresets'
import { sessionMinutes } from './presetMinutes'

const props = defineProps<{ week: WeekPlan; catalog: ModuleCatalog; immediate?: boolean; disabled?: boolean }>()
const emit = defineEmits<{ choose: [slots: WeekSlot[], replace: boolean]; fill: [modules: ModuleInstance[]] }>()
const show = ref(false)
const error = ref('')
const result = ref<PresetsView>()
const choices = computed(() => presetChoices(result.value?.presets ?? []))
const weeklyCount = computed(() => choices.value.filter(c => c.parts.length > 1).length)
const selectedId = ref('')
const selected = computed(() => choices.value.find(c => c.id === selectedId.value))
const weekly = computed(() => (selected.value?.parts.length ?? 0) > 1)
const replace = ref(false)
const day = ref(1)
const slotIndex = ref(0)
const target = ref<PresetTarget>('recommended')
const targetOptions = [
  { label: '按预设推荐', value: 'recommended' },
  { label: '沿用游戏内培养目标', value: 'cultivation' },
  { label: '沿用账号常用目标', value: 'account' },
]
function selectDay(value: number) {
  day.value = value
  slotIndex.value = 0
}
function selectPreset(choice: PresetChoice) {
  selectedId.value = choice.id
  if (choice.parts.length === 1) replace.value = false
  target.value = 'recommended'
  if (props.immediate && choice.parts.length > 1) selectDay(weekdayIn(props.week.timezone))
  else selectDay(slots.value[0]?.weekday ?? choice.parts[0].weekdays[0])
}
const definitions = computed(() => Object.fromEntries(props.catalog.modules.map(d => [d.kind, d])))
const available = (choice: PresetChoice) => choice.parts.every(part => presetAvailable(part, props.catalog))
const unavailable = computed(() => [...new Set(selected.value?.parts.flatMap(p => p.modules)
  .filter(m => !definitions.value[m.kind]?.available).map(m => definitions.value[m.kind]?.name ?? m.kind))])
const draft = computed(() => selected.value && available(selected.value)
  ? presetDraft(selected.value, props.week, props.catalog, target.value,
      props.immediate ? 'immediate' : replace.value ? 'replace' : 'append') : undefined)
const slots = computed(() => draft.value?.slots ?? [])
const daily = computed(() => slots.value.filter(s => s.weekday === day.value))
const preview = computed(() => props.immediate ? daily.value.slice(slotIndex.value, slotIndex.value + 1) : daily.value)
const overlapping = computed(() => !props.immediate && !replace.value && dayLabels.filter((_, i) =>
  slots.value.some(s => s.weekday === i + 1) && props.week.slots.some(s => s.weekday === i + 1)).join('、'))
const days = computed(() => dayLabels.map((label, i) => {
  const group = slots.value.filter(s => s.weekday === i + 1)
  const has = (kind: string) => group.some(s => s.modules.some(m => m.kind === kind))
  const caption = !group.length ? '已排' : group.length > 1 ? '两段'
    : has('volleyball') ? has('stamina') ? '周常' : '排球'
      : has('city_vitality') ? '1-1' : has('pearls') ? '展柜' : '日常'
  return { label, caption }
}))
function duration(slot: WeekSlot) {
  const [pc, nas] = sessionMinutes(slot)
  return `PC ${pc.toFixed(1)} / NAS ${nas.toFixed(1)} 分钟`
}
let request = 0
async function open() {
  const id = ++request
  replace.value = false
  show.value = true
  result.value = undefined
  error.value = ''
  try {
    const loaded = await api<PresetsView>('/catalog/presets')
    if (request !== id) return
    result.value = loaded
    const first = choices.value.find(available) ?? choices.value[0]
    if (first) selectPreset(first)
  } catch (e) {
    if (request === id) error.value = (e as Error).message
  }
}
function apply() {
  if (!show.value || props.disabled || !slots.value.length) return
  if (props.immediate) {
    if (!preview.value[0]) return
    emit('fill', preview.value[0].modules)
  } else emit('choose', slots.value, replace.value)
  show.value = false
}
</script>

<template>
  <NButton v-if="!shareId" size="small" secondary type="primary" :disabled="disabled" @click="open">
    <template #icon><Sparkles :size="15" aria-hidden="true"/></template>套用推荐预设
  </NButton>
  <NModal v-model:show="show" preset="card" title="套用推荐预设" content-style="overflow:auto"
    style="width:min(800px,94vw);max-height:92dvh">
    <p v-if="error" role="alert">{{ error }} <NButton @click="open">重试</NButton></p>
    <p v-else-if="!result" role="status">正在读取本地方案…</p>
    <template v-else-if="selected">
      <p class="source" :title="result.status.version || undefined">
        {{ result.status.source === 'remote' ? '已同步' : '内置方案' }}<template v-if="weeklyCount"> · {{ weeklyCount }} 套整周计划</template> · 其余参数沿用账号常用配置
      </p>
      <div v-if="weekly && !immediate" class="apply-mode" role="group" aria-label="套用方式">
        <label><input type="radio" v-model="replace" :value="false">追加到当前草稿</label>
        <label><input type="radio" v-model="replace" :value="true">替换当前账号整周草稿</label>
      </div>
      <div class="picker">
        <div class="choices" role="group" aria-label="选择预设">
          <button v-for="item in choices" :key="item.id" type="button"
            :aria-pressed="selectedId === item.id" @click="selectPreset(item)">
            <b>{{ item.name }}</b><small>{{ item.audience }}</small>
          </button>
        </div>
        <div class="preview">
          <b>{{ immediate ? '仅本次' : weekly ? '周一至周日' : selected.parts[0].weekdays.map(d => dayLabels[d-1]).join('、') }}
            <template v-if="draft && !immediate"> · {{ slots.length ? (replace ? '替换为 ' : '追加 ') + slots.length + ' 个手动时段' : '已有安排' }}</template>
          </b>
          <small class="mobile-audience">{{ selected.audience }}</small>
          <p>{{ selected.description }}</p>
          <template v-if="draft">
            <div v-if="weekly" class="preview-days" role="group" aria-label="预览日期">
              <button v-for="({ label, caption }, i) in days" :key="label" type="button"
                :aria-pressed="day === i+1" @click="selectDay(i+1)">
                <b>{{ label }}</b><small>{{ caption }}</small>
              </button>
            </div>
            <NSelect v-if="immediate && daily.length > 1" v-model:value="slotIndex" size="small" aria-label="本次时段"
              :options="daily.map((s,i) => ({ value:i, label:s.name }))"/>
            <label v-if="(immediate ? preview : slots).some(s => s.modules.some(m => m.kind === 'stamina'))" class="target">清体力目标
              <NSelect v-model:value="target" size="small" :options="targetOptions" aria-label="清体力目标"/>
            </label>
            <div v-if="preview.length" :key="day" class="details">
              <section v-for="slot in preview" :key="slot.id">
                <b v-if="weekly" class="slot-estimate">
                  <span v-if="daily.length > 1">{{ slot.modules.length === 1 ? '错峰排球' : '日常' }}</span>
                  约 {{ duration(slot) }}
                </b>
                <ol>
                  <li v-for="item in slot.modules" :key="item.id">
                    <ModuleIcon :kind="item.kind"/>
                    <div>
                      <b>{{ definitions[item.kind].name }}</b>
                      <small>{{ item.kind === 'redeem' ? '检查可用兑换码，无待领码时跳过' : moduleSummary(item, definitions[item.kind]) }}</small>
                      <small v-if="item.kind === 'stamina'">本轮体力预算 {{ item.params.stamina_budget }}</small>
                      <small v-if="weekly && item.kind === 'city_vitality'">自动配队 · 最长 {{ item.params.city.max_minutes }} 分钟 · 余额为 0 时跳过</small>
                    </div>
                  </li>
                </ol>
              </section>
            </div>
            <p v-else>已有安排，本次不追加。</p>
          </template>
          <p v-else role="alert">以下模块暂不可用，请选择其他方案。{{ unavailable.join('、') }}</p>
        </div>
      </div>
      <div class="safety" role="status">
        <template v-if="immediate">只填入当前预览的一个时段。确认执行前可修改，不会变更周计划。</template>
        <template v-else>
          <div v-if="draft?.skipped.length">{{ draft.skipped.map(d => dayLabels[d-1]).join('、') }}已有{{ weekly ? '日常' : '同一时段' }}，本次跳过。{{ weekly ? '如需更换，请选择替换整周草稿。' : '' }}</div>
          <div v-if="draft?.leagueDay">{{ dayLabels[draft.leagueDay-1] }}已有周常联赛，本次不重复添加排球。</div>
          <div v-if="overlapping">{{ overlapping }}还有其他时段，请错峰执行。</div>
          <div v-if="replace">将移除当前账号整周的 {{ week.slots.length }} 个原有时段及其定时。</div>
          <template v-else>保留原有排班。</template>仅修改当前账号草稿，保存周计划后生效。
        </template>
      </div>
    </template>
    <p v-else>暂无可用的预设。</p>
    <template #footer>
      <div class="controls">
        <NButton @click="show = false">取消</NButton>
        <NButton type="primary" :disabled="disabled || !slots.length" @click="apply">{{ immediate ? '填入临时清单' : replace ? '替换整周草稿' : '追加到周计划草稿' }}</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.picker { display:grid; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); gap:18px; }
.choices { display:flex; flex-direction:column; gap:8px; max-height:55vh; overflow:auto; }
.picker button { text-align:left; padding:12px; color:var(--text); font:inherit; border:1px solid var(--border);
  border-radius:10px; background:var(--surface); cursor:pointer; overflow-wrap:anywhere; }
.picker button[aria-pressed=true] { color:var(--accent); border-color:var(--accent);
  background:color-mix(in srgb,var(--accent) 8%,var(--surface)); }
.picker button:focus-visible { outline:2px solid var(--accent); outline-offset:-3px; }
small,.source,.safety,.preview p { color:var(--muted); font-size:13px; line-height:1.6; overflow-wrap:anywhere; }
small { display:block; margin-top:3px; }
.source { margin:0 0 14px; }
.apply-mode { display:flex; flex-wrap:wrap; gap:6px 18px; margin-bottom:14px; }
.apply-mode label { display:flex; align-items:center; gap:5px; cursor:pointer; font-size:13px; }
.apply-mode input { margin:0; accent-color:var(--accent); }
.slot-estimate span { margin-right:6px; }
.target { display:grid; grid-template-columns:auto minmax(0,1fr); align-items:center; gap:8px; margin:10px 0; }
.preview { overflow-wrap:anywhere; }
.preview p { margin:5px 0 12px; }
.choices small,.mobile-audience { white-space:pre-line; }
.mobile-audience { display:none; }
.preview-days { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); gap:4px; margin-bottom:10px; }
.preview-days button { padding:5px 0; text-align:center; font-size:13px; border-radius:7px; }
.preview-days small { margin:0; font-size:11px; }
.details { max-height:32vh; overflow:auto; }
.details section > b { display:block; padding:6px 8px; background:var(--surface-muted); font-size:13px; }
ol { list-style:none; padding:0; margin:0; }
li { padding:8px 0; display:flex; align-items:center; gap:10px; border-top:1px solid var(--border); }
li b { font-size:13px; }
.safety { margin:16px 0 0; padding:12px; border-radius:8px; color:var(--text-secondary); background:var(--surface-muted); }
.safety div { color:var(--warning-text); }
.controls { display:flex; gap:8px; justify-content:flex-end; flex-wrap:wrap; }
@media (max-width:650px) {
  .picker { grid-template-columns:minmax(0,1fr); gap:12px; }
  .choices { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); max-height:20vh; gap:6px; }
  .choices button { padding:8px; font-size:13px; }
  .choices small { display:none; }
  .mobile-audience { display:block; }
  .preview-days { gap:2px; }
  .preview-days button { font-size:12px; }
  .details { max-height:28vh; }
  .safety { margin-top:10px; padding:8px; }
}
</style>
