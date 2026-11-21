<script setup lang="ts">
import { NCheckbox, NInputNumber, NSelect } from 'naive-ui'

const config = defineModel<Record<string, any>>({ required: true })
const teams = Array.from({ length: 10 }, (_, index) => ({ label: `第 ${index + 1} 队`, value: index + 1 }))
</script>

<template>
  <div class="field-grid">
    <label>路线<NSelect v-model:value="config.route" :options="[{ label: '早雾（B）', value: 'B' }, { label: '残虹（C）', value: 'C' }]" /></label>
    <label>游戏编队<NSelect clearable v-model:value="config.team_slot" :options="teams" placeholder="当前编队" /></label>
    <label>连续轮数<NInputNumber clearable v-model:value="config.max_rounds" :min="1" placeholder="持续直到停止或达到时限" /></label>
    <label>模块时限（分钟）<NInputNumber clearable v-model:value="config.max_minutes" :min="1" :max="240" placeholder="沿用任务时限" /></label>
  </div>
  <NCheckbox v-model:checked="config.continue_on_failure">路线失败后继续下一轮（失败计入轮数）</NCheckbox>
  <p class="helper">{{ config.route==='C' ? '1 号残虹点按 G 避战，1、4 号战斗，3 号薄荷跑图。' : '1 号翳长按 Shift 避战，3 号薄荷跑图，4 号早雾控怪和战斗。' }} 每轮结算后在小吱处再次入场。</p>
</template>
