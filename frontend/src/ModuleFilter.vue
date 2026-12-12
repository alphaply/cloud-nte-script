<script setup lang="ts">
import { NInput } from 'naive-ui'
import { frequencies, type ModuleFrequency } from './moduleFrequency'

const group = defineModel<ModuleFrequency>('group', { required: true })
const search = defineModel<string>('search', { required: true })
defineProps<{ hideAll?: boolean }>()
</script>

<template>
  <div class="module-filter">
    <div role="group" aria-label="按推荐频率筛选">
      <template v-for="(name, key) in frequencies" :key="key">
        <button v-if="key !== 'all' || !hideAll" type="button"
          :aria-pressed="!search.trim() && group === key"
          @click="search = ''; group = key">{{ name }}</button>
      </template>
    </div>
    <NInput v-model:value="search" clearable size="small" placeholder="跨分类搜索模块、周本或玩法"
            :input-props="{ 'aria-label': '查找模块' }"/>
  </div>
</template>

<style scoped>
.module-filter { display:grid; gap:9px; min-width:0; }
.module-filter > div { display:flex; padding:3px; border-radius:9px; background:var(--surface-muted); border:1px solid var(--border); }
button { flex:auto; padding:7px 2px; font:inherit; font-size:12px; min-height:32px; color:var(--text-secondary); background:none; border:none; border-radius:6px; cursor:pointer; }
button:hover, button[aria-pressed=true] { color:var(--accent); background:var(--surface); }
button[aria-pressed=true] { font-weight:600; box-shadow:var(--shadow-soft); }
@media (pointer:coarse) { button { min-height:40px; } }
</style>
