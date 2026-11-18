<script setup lang="ts">
import { NSelect } from 'naive-ui'

const slot = defineModel<number | null>()
const teams = Array.from({ length: 6 }, (_, index) => ({
  label: `第 ${index + 1} 队`,
  value: index + 1,
}))
</script>

<template>
  <label>战斗队伍
    <NSelect v-model:value="slot" :options="teams" clearable placeholder="使用游戏当前队伍" aria-label="战斗队伍"/>
  </label>
</template>
