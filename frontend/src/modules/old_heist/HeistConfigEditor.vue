<script setup lang="ts">
import { computed } from 'vue'
import { NInputNumber, NSelect, NSwitch } from 'naive-ui'

const config = defineModel<Record<string, any>>({ required: true })
const slots = [1, 2, 3, 4].map(value => ({ label: `${value} 号位`, value }))
const teams = Array.from({ length: 6 }, (_, index) => ({ label: `第 ${index + 1} 队`, value: index + 1 }))
const routes = [{ label: '早雾避战路线', value: 'B' }, { label: '残虹避战路线', value: 'C' }]
const methods = [{ label: '长按 Shift', value: 'shift' }, { label: '长按普攻', value: 'attack' }, { label: '点按 G', value: 'g' }]
const fighters = computed<number[]>(() => config.value.fighter_slots ?? [2, 4])

function selectRoute(route: string) {
  config.value.route = route
  if (route === 'C') config.value.avoid_method = 'g'
  else if (config.value.avoid_method === 'g') config.value.avoid_method = 'shift'
}

function selectMethod(method: string) {
  config.value.avoid_method = method
  config.value.route = method === 'g' ? 'C' : 'B'
}

function selectFighter(index: number, slot: number) {
  const next = [...fighters.value]
  if (next[1 - index] === slot) next[1 - index] = next[index]
  next[index] = slot
  config.value.fighter_slots = next
}
</script>

<template>
  <div class="field-grid">
    <label>运行轮数<NInputNumber v-model:value="config.max_rounds" :min="1" :max="100" :precision="0" /></label>
    <label>游戏编队<NSelect v-model:value="config.team_slot" :options="teams" /></label>
    <label>路线<NSelect :value="config.route" :options="routes" @update:value="selectRoute" /></label>
    <label>跑图角色（建议使用主角）<NSelect v-model:value="config.runner_slot" :options="slots" /></label>
    <label v-for="index in [0, 1]" :key="index">战斗角色 {{ index + 1 }}
      <NSelect :value="fighters[index]" :options="slots" @update:value="selectFighter(index, $event)" />
    </label>
    <label>避战角色<NSelect v-model:value="config.avoider_slot" :options="slots" /></label>
    <label>避战方式<NSelect :value="config.avoid_method" :options="methods" @update:value="selectMethod" /></label>
    <label>办公层起步等待（秒）<NInputNumber v-model:value="config.office_delay_seconds" :min="0" :max="30" :precision="0" /></label>
    <label v-if="config.route === 'C'">藏品层起步等待（秒）<NInputNumber v-model:value="config.gallery_delay_seconds" :min="0" :max="30" :precision="0" /></label>
    <label>运行前检查镜头设置<NSwitch v-model:value="config.check_camera" /></label>
  </div>
</template>
