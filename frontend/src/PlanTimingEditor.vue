<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NCheckbox, NInput, NSelect, NSwitch, NTimePicker, useMessage } from 'naive-ui'
import { days, dayLabels, parseTiming, timingCron, type Timing } from './schedule'
import { TIMEZONE_OPTIONS } from './theme'
import type { PlanTiming } from './plans'

const model = defineModel<PlanTiming>({ required: true })
const message = useMessage()
const custom = ref(parseTiming(model.value.cron).frequency === 'custom')
watch(
  () => model.value.id,
  () => {
    custom.value = parseTiming(model.value.cron).frequency === 'custom'
  },
)
const timing = computed(() => ({
  ...parseTiming(model.value.cron),
  ...(custom.value ? { frequency: 'custom' as const } : {}),
}))

function update(patch: Partial<Timing>) {
  const next = { ...timing.value, ...patch }
  if (next.frequency === 'weekly' && !next.weekdays.length) return
  try {
    const cron = timingCron(next)
    custom.value = next.frequency === 'custom'
    model.value.cron = cron
  } catch (e) {
    message.warning((e as Error).message)
  }
}

function toggle(day: string, enabled: boolean) {
  update({
    weekdays: enabled
      ? [...timing.value.weekdays, day]
      : timing.value.weekdays.filter(d => d !== day),
  })
}
</script>

<template>
  <div class="timing-row">
    <NSwitch v-model:value="model.enabled" aria-label="启用此运行时间" />
    <NSelect
      :value="timing.frequency"
      :options="[
        { label: '每天', value: 'daily' },
        { label: '工作日', value: 'workdays' },
        { label: '指定星期', value: 'weekly' },
        { label: '高级规则', value: 'custom' },
      ]"
      @update:value="value => update({ frequency: value })"
    />
    <NTimePicker
      v-if="timing.frequency !== 'custom'"
      :formatted-value="timing.time || '08:00'"
      value-format="HH:mm"
      format="HH:mm"
      :actions="['confirm']"
      :input-props="{ 'aria-label': '运行时刻' }"
      @update:formatted-value="value => { if (value) update({ time: value }) }"
    />
    <NInput
      v-else
      :value="model.cron"
      placeholder="Cron"
      @update:value="value => (model.cron = value)"
    />
    <NSelect
      v-model:value="model.timezone"
      filterable
      tag
      :options="TIMEZONE_OPTIONS"
      aria-label="计划时区"
    />
  </div>
  <div v-if="timing.frequency === 'weekly'" class="timing-days">
    <NCheckbox
      v-for="(day, i) in days"
      :key="day"
      :checked="timing.weekdays.includes(day)"
      @update:checked="value => toggle(day, value)"
    >
      {{ dayLabels[i] }}
    </NCheckbox>
  </div>
</template>

<style scoped>
.timing-row {
  display: grid;
  grid-template-columns: 44px 130px 132px minmax(160px, 1fr);
  gap: 12px;
  align-items: center;
}

.timing-days {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 12px;
}

@media (max-width: 700px) {
  .timing-row {
    grid-template-columns: 44px 1fr 1fr;
  }

  .timing-row > :last-child {
    grid-column: 2 / 4;
  }
}
</style>
