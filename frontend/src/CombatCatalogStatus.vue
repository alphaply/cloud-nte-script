<script setup lang="ts">
import { computed } from 'vue'
import { roleNames, type Catalog, type Pack } from './profileStrategies'

const props = defineProps<{ catalog?: Catalog; overrides: Pack; inherited?: boolean; sequence?: boolean; error: string }>()
const names = computed(() => props.overrides.profiles.map(p => p.character).join('、'))
const roles = { ...roleNames, sustain: '生存', buffer: '增益' }
</script>

<template>
  <div class="catalog-status" aria-live="polite">
    <p v-if="inherited">
      继承全局角色档案<template v-if="!sequence && catalog?.source === 'remote'"> · 已自动应用同步目录（{{ catalog.profiles.length }} 位角色）</template>
      <template v-else-if="!sequence && catalog && !names"> · 使用内置策略</template>
      <template v-if="names"> · 全局覆盖：{{ names }}</template>
    </p>
    <p v-if="sequence">当前使用固定出招序列。切换为自动战斗后，才会按角色档案排轴。</p>
    <p v-else-if="error" role="alert">无法确认当前角色档案：{{ error }}</p>
    <p v-else-if="!catalog">正在读取角色档案…</p>
    <template v-else-if="catalog.source === 'remote'">
      <strong v-if="!inherited">在线角色档案已自动生效 · 共 {{ catalog.profiles.length }} 位角色（{{ catalog.version.slice(0, 8) }}）</strong>
      <p>战斗时会按当前队伍自动匹配角色出招并排轴。<template v-if="!inherited">仅在需要微调某位角色的参数时，才需在下方添加自定义覆盖。</template></p>
      <details>
        <summary>查看角色与定位<span v-if="inherited">（{{ catalog.version.slice(0, 8) }}）</span></summary>
        <ul><li v-for="profile in catalog.profiles" :key="profile.character">{{ profile.character }} · {{ roles[profile.role] }}</li></ul>
      </details>
    </template>
    <p v-else>当前使用内置档案（{{ catalog.profiles.length }} 位角色）。建议前往「系统设置 → 在线资源」同步完整角色档案。</p>
  </div>
</template>

<style scoped>
.catalog-status { margin-top: 14px; padding: 14px; border-radius: 10px; background: var(--surface-muted); font-size: 13px; line-height: 1.7; }
p { margin: 0; }
summary { cursor: pointer; color: var(--text-secondary); }
ul { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 0; padding: 0; list-style: none; }
li { padding: 2px 8px; border: 1px solid var(--border); border-radius: 12px; }
</style>
