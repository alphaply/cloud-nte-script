<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NModal, NSelect } from 'naive-ui'
import { Sparkles } from 'lucide-vue-next'
import { api, shareId } from './api'
import { dayLabels } from './schedule'
import ModuleIcon from './ModuleIcon.vue'
import type { ModuleCatalog } from './plans'
import { moduleSummary, type WeekPlan } from './weekPlan'
import { presetAvailable, presetModules, withPresetTarget, type Preset, type PresetsView, type PresetTarget } from './playerCatalog'

const props = defineProps<{ week: WeekPlan; catalog: ModuleCatalog; immediate?: boolean; disabled?: boolean }>()
const emit = defineEmits<{ choose: [preset: Preset] }>()
const show = ref(false)
const error = ref('')
const result = ref<PresetsView>()
const selectedId = ref('')
const target = ref<PresetTarget>('recommended')
const targetOptions = [
  { label: '按预设推荐', value: 'recommended' },
  { label: '沿用游戏内培养目标', value: 'cultivation' },
  { label: '沿用账号常用目标', value: 'account' },
]
function selectPreset(id: string) {
  selectedId.value = id
  target.value = 'recommended'
}
const selected = computed(() => {
  const item = result.value?.presets.find(p => p.id === selectedId.value)
  return item && withPresetTarget(item, target.value)
})
const definitions = computed(() => Object.fromEntries(props.catalog.modules.map(d => [d.kind, d])))
const available = computed(() => selected.value && presetAvailable(selected.value, props.catalog))
const preview = computed(() => selected.value && available.value
  ? presetModules(selected.value, props.week, props.catalog) : [])
let request = 0
async function open() {
  const id = ++request
  show.value = true
  result.value = undefined
  error.value = ''
  try {
    const loaded = await api<PresetsView>('/catalog/presets')
    if (request !== id) return
    result.value = loaded
    selectPreset((loaded.presets.find(p => presetAvailable(p, props.catalog)) ?? loaded.presets[0])?.id)
  } catch (e) {
    if (request === id) error.value = (e as Error).message
  }
}
function apply() {
  if (props.disabled || !available.value || !selected.value) return
  emit('choose', selected.value)
  show.value = false
}
</script>

<template>
  <NButton v-if="!shareId" size="small" secondary type="primary" :disabled="disabled" @click="open">
    <template #icon><Sparkles :size="15" aria-hidden="true"/></template>套用推荐预设
  </NButton>
  <NModal v-model:show="show" preset="card" title="套用推荐预设" style="width:min(720px,94vw);max-height:92dvh;overflow:auto">
    <p v-if="error" role="alert">{{ error }} <NButton @click="open">重试</NButton></p>
    <p v-else-if="!result" role="status">正在读取本地方案…</p>
    <template v-else-if="selected">
      <p class="source" :title="result.status.version || undefined">{{ result.status.source === 'remote' ? '已同步 · ' + result.status.version?.slice(0,8) : '内置方案' }} · 共 {{ result.presets.length }} 套 · 其余参数沿用账号常用配置</p>
      <div class="picker">
        <div class="choices" role="group" aria-label="选择预设">
          <button v-for="item in result.presets" :key="item.id" type="button"
            :aria-pressed="selectedId === item.id" @click="selectPreset(item.id)">
            <b>{{ item.name }}</b><small>{{ item.audience }}</small>
          </button>
        </div>
        <div class="preview">
          <b>{{ immediate ? '仅本次' : selected.weekdays.map(day => dayLabels[day-1]).join('、') }} · {{ selected.modules.length }} 个模块</b>
          <p>{{ selected.description }}</p>
          <label v-if="preview.some(item => item.kind === 'stamina')" class="target">清体力目标
            <NSelect v-model:value="target" size="small" :options="targetOptions" aria-label="清体力目标"/>
          </label>
          <ol v-if="available">
            <li v-for="item in preview" :key="item.kind">
              <ModuleIcon :kind="item.kind"/>
              <div>
                <b>{{ definitions[item.kind].name }}</b>
                <small>{{ moduleSummary(item, definitions[item.kind]) }}</small>
                <small v-if="item.kind === 'stamina'">本轮体力预算 {{ item.params.stamina_budget }}</small>
              </div>
            </li>
          </ol>
          <p v-else role="alert">以下模块暂不可用，请选择其他方案。{{ selected.modules.filter(m => !definitions[m.kind]?.available).map(m => definitions[m.kind]?.name ?? m.kind).join('、') }}</p>
        </div>
      </div>
      <p class="safety">{{ immediate ? '只填入临时清单，确认执行前可修改。不会变更周计划。' :
        '只追加手动时段，保留原有排班。核对草稿后再保存，不会自动开始运行。' }}</p>
    </template>
    <template #footer>
      <div class="controls">
        <NButton @click="show = false">取消</NButton>
        <NButton type="primary" :disabled="disabled || !available" @click="apply">{{ immediate ? '填入临时清单' : '追加到周计划草稿' }}</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.picker { display:grid; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); gap:18px; }
.choices { display:flex; flex-direction:column; gap:8px; max-height:45vh; overflow:auto; }
.choices button { text-align:left; padding:12px; color:var(--text); font:inherit; border:1px solid var(--border);
  border-radius:10px; background:var(--surface); cursor:pointer; overflow-wrap:anywhere; }
.choices button[aria-pressed=true] { color:var(--accent); border-color:var(--accent);
  background:color-mix(in srgb,var(--accent) 8%,var(--surface)); }
.choices button:focus-visible { outline:2px solid var(--accent); outline-offset:-3px; }
small,.source,.safety,.preview p { color:var(--muted); font-size:13px; line-height:1.6; overflow-wrap:anywhere; }
small { display:block; margin-top:3px; }
.source { margin:0 0 14px; }
.target { display:grid; grid-template-columns:auto minmax(0,1fr); align-items:center; gap:8px; margin-bottom:10px; }
.preview { overflow-wrap:anywhere; }
.preview p { margin:5px 0 12px; }
ol { list-style:none; padding:0; margin:0; max-height:37vh; overflow:auto; }
li { padding:8px 0; display:flex; align-items:center; gap:10px; border-top:1px solid var(--border); }
li b { font-size:13px; }
.safety { margin:16px 0 0; padding:12px; border-radius:8px; color:var(--text-secondary); background:var(--surface-muted); }
.controls { display:flex; gap:8px; justify-content:flex-end; }
@media (max-width:620px) { .picker { grid-template-columns:minmax(0,1fr); } .choices { max-height:25vh; } }
</style>
