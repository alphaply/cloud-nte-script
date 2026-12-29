<script setup lang="ts">
import { defaultTimeoutMinutes, protectionHint } from './protection'
import { computed, ref } from 'vue'
import {
  NButton,
  NCheckbox,
  NCheckboxGroup,
  NInput,
  NInputNumber,
  NRadioButton,
  NRadioGroup,
  NTag,
  NTimePicker,
} from 'naive-ui'
import { shareId } from './api'
import CombatProfiles from './CombatProfiles.vue'
import SlotModuleList from './SlotModuleList.vue'
import { cloneData, type ModuleCatalog } from './plans'
import { dayLabels } from './schedule'
import type { WeekSlot, WeekPlan } from './weekPlan'

const QUICK_TIMES = computed(() => [
  { value: refresh.value, label: refresh.value + ' 刷新后' },
  { value: '08:00', label: '08:00 早间' },
  { value: '12:30', label: '12:30 午间' },
  { value: '20:00', label: '20:00 晚间' },
])

const props = defineProps<{
  slot: WeekSlot
  week: WeekPlan
  creating: boolean
  catalog: ModuleCatalog
  accountName: string
  targets: any
}>()
const emit = defineEmits<{
  close: []
  apply: [slot: WeekSlot, days: number[]]
  common: [kind: string, params: Record<string, any>]
}>()
const form = ref(cloneData(props.slot))
const refresh = computed(()=>String(form.value.inherit_advanced ? props.week.base.refresh_hour : form.value.defaults.refresh_hour).padStart(2,'0')+':10')
const selected = ref<number[]>(props.creating ? [1, 2, 3, 4, 5, 6, 7] : [form.value.weekday])
const conflicts = computed(() =>
  form.value.automatic && form.value.time
    ? selected.value.filter(d =>
        props.week.slots.some(
          s =>
            s.id !== form.value.id &&
            s.weekday === d &&
            s.automatic &&
            s.time === form.value.time,
        ),
      )
    : [],
)
const daySelectionKind = computed(() => {
  const sorted = [...selected.value].sort((a, b) => a - b).join(',')
  if (sorted === '1,2,3,4,5,6,7') return 'all'
  if (sorted === '1,2,3,4,5') return 'workdays'
  if (sorted === '6,7') return 'weekend'
  return ''
})

function setMode(auto: boolean) {
  form.value.automatic = auto
  if (auto && !form.value.time) {
    form.value.time = '08:00'
  }
}

function setTime(value: string | null) {
  form.value.time = value || null
}
</script>

<template>
  <article class="week-slot slot-form">
    <div class="slot-fields">
      <label class="field-name">
        <span>时段名称</span>
        <NInput v-model:value="form.name" maxlength="80" placeholder="例如：每日日常" aria-label="时段名称" />
      </label>

      <div class="field-mode">
        <span class="field-caption">运行方式</span>
        <NRadioGroup :value="form.automatic" size="medium" @update:value="setMode">
          <NRadioButton :value="false">手动按需</NRadioButton>
          <NRadioButton :value="true">定时自动</NRadioButton>
        </NRadioGroup>
      </div>

      <div v-if="form.automatic" class="field-time">
        <span class="field-caption">运行时间（24 小时制）</span>
        <div class="time-picker-row">
          <NTimePicker
            :formatted-value="form.time || '08:00'"
            value-format="HH:mm"
            format="HH:mm"
            :actions="['confirm']"
            :input-props="{ 'aria-label': '运行时间' }"
            placeholder="选择 24 小时时刻"
            @update:formatted-value="setTime"
          />
          <div class="quick-time-chips">
            <NButton
              v-for="item in QUICK_TIMES"
              :key="item.value"
              size="tiny"
              :type="form.time === item.value ? 'primary' : 'default'"
              secondary
              @click="setTime(item.value)"
            >
              {{ item.label }}
            </NButton>
          </div>
        </div>
      </div>

      <div class="field-zone">
        <span class="field-caption">账号时区</span>
        <NTag size="small" :bordered="false" type="info">{{ week.timezone }}</NTag>
      </div>
    </div>

    <div v-if="creating" class="slot-days">
      <div class="mode-options">
        <NButton size="small" :type="daySelectionKind === 'all' ? 'primary' : 'default'" secondary @click="selected = [1, 2, 3, 4, 5, 6, 7]">每天</NButton>
        <NButton size="small" :type="daySelectionKind === 'workdays' ? 'primary' : 'default'" secondary @click="selected = [1, 2, 3, 4, 5]">工作日</NButton>
        <NButton size="small" :type="daySelectionKind === 'weekend' ? 'primary' : 'default'" secondary @click="selected = [6, 7]">周末</NButton>
      </div>
      <NCheckboxGroup v-model:value="selected" class="week-check-days">
        <NCheckbox v-for="(label, i) in dayLabels" :key="label" :value="i + 1">{{ label }}</NCheckbox>
      </NCheckboxGroup>
    </div>

    <p v-if="conflicts.length" class="slot-conflict" role="status">
      {{ conflicts.map(d => dayLabels[d - 1]).join('、') }} 已有 {{ form.time }} 的时段，添加后将分别触发。
    </p>

    <SlotModuleList
      :slot="form"
      :week="week"
      :targets="targets"
      :catalog="catalog"
      :account-name="accountName"
      @common="(kind, p) => emit('common', kind, p)"
    />

    <div class="week-form">
      <label>时段保护上限（分钟，可选）
        <NInputNumber :value="form.inherit_timeout ? null : form.timeout_seconds / 60" clearable
          :placeholder="'继承默认 · '+(week.default_timeout_minutes ?? defaultTimeoutMinutes)+' 分钟'" :min="1" :max="420" :precision="0"
          @update:value="v => { form.inherit_timeout = v === null; form.timeout_seconds = (v ?? week.default_timeout_minutes ?? defaultTimeoutMinutes) * 60 }"/>
      </label>
      <p v-if="protectionHint(form.modules,form.timeout_seconds)" class="helper">{{protectionHint(form.modules,form.timeout_seconds)}}</p>
      <p class="helper">战斗策略与刷新时间请到
        <template v-if="!shareId"><a href="#/system/strategy">系统设置 → 战斗与执行策略</a> 或 </template>
        <a href="#/workspace">工作台 → 账号设置</a> 调整。
      </p>
      <NCheckbox v-model:checked="form.inherit_advanced">继承账号高级参数（取消勾选可单独设置本时段的角色档案）</NCheckbox>
    </div>
    <div v-if="!form.inherit_advanced && targets?.combat_profiles">
      <p class="helper">此时段将固定当前高级参数，包括刷新时间，不再跟随账号更新。没有自定义的角色仍会使用最新同步档案。</p>
      <CombatProfiles v-model="form.defaults.combat.character_profiles" scope="时段" :sequence="form.defaults.combat.mode === 'sequence'"
        v-model:preferred-main-dps="form.defaults.combat.preferred_main_dps" :account-id="targets.accountId"
        :builtin="targets.combat_profiles" :defaults="targets.default_combat_profile"/>
    </div>

    <footer class="week-modal-actions">
      <NButton @click="emit('close')">取消</NButton>
      <NButton
        type="primary"
        :disabled="!form.name.trim() || (form.automatic && !form.time) || !selected.length"
        @click="emit('apply', form, selected)"
      >
        {{ creating ? '添加到 ' + selected.length + ' 天' : '应用时段' }}
      </NButton>
    </footer>
  </article>
</template>

<style scoped>
.slot-fields {
  display: flex;
  align-items: flex-start;
  gap: 20px;
  flex-wrap: wrap;
  background: var(--surface-muted);
  border-bottom: 1px solid var(--border);
}

.field-name {
  min-width: 190px;
  flex: 0 1 220px;
}

.field-mode,
.field-time,
.field-zone,
.field-name {
  display: grid;
  gap: 7px;
}

.field-name > span,
.field-caption {
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
}

.field-time {
  flex: 1 1 300px;
}

.time-picker-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.time-picker-row :deep(.n-time-picker) {
  width: 136px;
}

.quick-time-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.slot-fields,
.slot-days,
.advanced,
.week-modal-actions,
.slot-conflict {
  padding: 16px 20px;
}

.slot-days {
  border-bottom: 1px solid var(--border);
}

.slot-conflict {
  margin: 0;
  color: var(--warning-text);
  background: var(--warning-surface);
  border-bottom: 1px solid var(--warning-border);
  font-size: 13px;
}

.advanced {
  border-top: 1px solid var(--border);
}

.advanced summary {
  cursor: pointer;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
}

.advanced .week-form {
  margin-top: 14px;
  max-width: 540px;
}

.advanced .week-form > label {
  font-size: 12px;
  color: var(--text-secondary);
}

.week-modal-actions {
  border-top: 1px solid var(--border);
  background: var(--surface-muted);
}
</style>
