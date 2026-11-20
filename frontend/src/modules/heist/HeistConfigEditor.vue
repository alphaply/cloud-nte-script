<script setup lang="ts">
import { NInputNumber, NSelect } from 'naive-ui'

const config = defineModel<Record<string, any>>({ required: true })
const teams = Array.from({ length: 10 }, (_, index) => ({ label: `第 ${index + 1} 队`, value: index + 1 }))
</script>

<template>
  <div class="field-grid">
    <label>游戏编队<NSelect clearable v-model:value="config.team_slot" :options="teams" placeholder="当前编队" /></label>
    <label>模块时限（分钟）<NInputNumber clearable v-model:value="config.max_minutes" :min="1" :max="240" placeholder="沿用任务时限" /></label>
  </div>
  <p class="helper">B 线单轮 · 1 号翳长按 Shift 避战，3 号薄荷跑图，4 号早雾控怪和战斗。请在所选编队中按此顺序放置角色。</p>
</template>
