<script setup lang="ts">
import { computed } from 'vue'
import { NInputNumber, NSelect } from 'naive-ui'

const config = defineModel<Record<string, any>>({ required: true })
const slots = [1, 2, 3, 4].map(value => ({ label: `${value} 号位`, value }))
const teams = Array.from({ length: 10 }, (_, index) => ({ label: `第 ${index + 1} 队`, value: index + 1 }))
const routes = [
  { label: '路径 1 · A 原始路线', value: 'A' },
  { label: '路径 2 · A/B 合并路线', value: 'B' },
  { label: '路径 3 · C 残虹避战', value: 'C' },
]
const methods = [
  { label: '翳 · 长按 Shift', value: 'shift' },
  { label: '浔 · 长按攻击', value: 'attack' },
  { label: '残虹 · 点按 G', value: 'g' },
]
const availableMethods = computed(() => methods.filter(m =>
  config.value.route === 'A' || (config.value.route === 'C' ? m.value === 'g' : m.value !== 'g')))
function selectRoute(route: string) {
  config.value.route = route
  if (route === 'C') config.value.avoid_method = 'g'
  if (route === 'B' && config.value.avoid_method === 'g') config.value.avoid_method = 'shift'
}
function setAvoider(slot: number | null) {
  config.value.avoider = ''
  config.value.avoider_slot = slot
}
</script>

<template>
  <div class="field-grid">
    <label>循环次数（0 为持续运行）<NInputNumber v-model:value="config.max_rounds" :min="0" :precision="0" /></label>
    <label>路径<NSelect :value="config.route" :options="routes" @update:value="selectRoute" /></label>
    <label>战斗角色（选 1–2 个）<NSelect multiple :max="2" v-model:value="config.fighter_slots" :options="slots" /></label>
    <label>跑图角色<NSelect v-model:value="config.runner_slot" :options="slots" /></label>
    <label>避战角色<NSelect :clearable="config.route !== 'C'" :value="config.avoider_slot" :options="slots" placeholder="未选择" @update:value="setAvoider" /></label>
    <label>避战方式<NSelect v-model:value="config.avoid_method" :options="availableMethods" /></label>
    <label>游戏编队<NSelect clearable v-model:value="config.team_slot" :options="teams" placeholder="当前编队" /></label>
    <label>模块时限（分钟）<NInputNumber clearable v-model:value="config.max_minutes" :min="1" :max="240" placeholder="沿用任务时限" /></label>
  </div>
  <p class="helper">从可与小吱互动处开始。关闭移动镜头修正，开启按下锁定镜头回正，并携带复活道具。路径 2 留空避战位可走 A 分支；使用翳时，早雾应在所选战斗角色中号位最小。路径 3 需要将避战位设为残虹。</p>
</template>
