<script setup lang="ts">
import { computed } from 'vue'
import { NCheckbox, NInputNumber, NSelect } from 'naive-ui'

const config = defineModel<Record<string, any>>({ required: true })
const teams = Array.from({ length: 6 }, (_, index) => ({ label: `第 ${index + 1} 队`, value: index + 1 }))
const slotOptions = [1, 2, 3, 4].map(n => ({ label: `${n} 号位`, value: n }))
const avoidMethods = [
  { label: '长按 Shift（翳）', value: 'shift' },
  { label: '长按攻击（浔）', value: 'attack' },
  { label: '点按 G（残虹）', value: 'g' },
]

function onRouteChange(route: 'B' | 'C') {
  config.value.route = route
  if (route === 'C') {
    config.value.avoid_method = 'g'
    config.value.avoider_slot = 1
    config.value.runner_slot = 3
    config.value.fighter_slots = [1, 4]
  } else {
    config.value.avoid_method = 'shift'
    config.value.avoider_slot = 1
    config.value.runner_slot = 3
    config.value.fighter_slots = [4]
  }
}

function updateFighters(values: number[]) {
  if (Array.isArray(values) && values.length >= 1) {
    config.value.fighter_slots = values.slice(-2)
  }
}

const methodLabel = computed(
  () =>
    ({
      shift: '长按 Shift 避战',
      attack: '长按攻击避战',
      g: '点按 G 避战',
    })[config.value.avoid_method as string] || '长按 Shift 避战'
)
</script>

<template>
  <div class="field-grid">
    <label>路线<NSelect :value="config.route || 'B'" :options="[{ label: '早雾（B）', value: 'B' }, { label: '残虹（C）', value: 'C' }]" @update:value="onRouteChange" /></label>
    <label>游戏编队（1~6 队）<NSelect clearable v-model:value="config.team_slot" :options="teams" placeholder="当前编队" /></label>
    <label>避战方式<NSelect :value="config.avoid_method || 'shift'" :options="avoidMethods" @update:value="v => config.avoid_method = v" /></label>
    <label>避战角色号位<NSelect clearable :value="config.avoider_slot ?? null" :options="slotOptions" placeholder="不启用避战" @update:value="v => config.avoider_slot = v" /></label>
    <label>跑图角色号位<NSelect :value="config.runner_slot ?? 3" :options="slotOptions" @update:value="v => config.runner_slot = v" /></label>
    <label>战斗角色号位（1~2 位）<NSelect multiple :value="config.fighter_slots || [4]" :options="slotOptions" @update:value="updateFighters" /></label>
    <label>连续轮数<NInputNumber clearable v-model:value="config.max_rounds" :min="1" placeholder="持续直到停止或达到时限" /></label>
    <label>模块时限（分钟）<NInputNumber clearable v-model:value="config.max_minutes" :min="1" :max="240" placeholder="沿用任务时限" /></label>
  </div>
  <div class="heist-checks">
    <NCheckbox :checked="config.check_camera !== false" @update:checked="v => config.check_camera = v">启动前检查镜头设置</NCheckbox>
    <NCheckbox :checked="config.restore_party !== false" @update:checked="v => config.restore_party = v">结束后切回原编队</NCheckbox>
    <NCheckbox v-model:checked="config.continue_on_failure">路线失败后继续下一轮（失败计入轮数）</NCheckbox>
  </div>
  <p class="helper">路线 {{ config.route || 'B' }}：{{ config.avoider_slot ? `${config.avoider_slot} 号位${methodLabel}` : '不切人避战' }}，{{ (config.fighter_slots || [4]).join('、') }} 号位战斗，{{ config.runner_slot ?? 3 }} 号位跑图。每轮结算后在小吱处再次入场。</p>
</template>

<style scoped>
.heist-checks{display:flex;flex-wrap:wrap;gap:10px 18px;margin:10px 0 12px}
</style>
