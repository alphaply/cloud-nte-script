<script setup lang="ts">
import { computed } from 'vue'
import { expiryLabel } from './moduleExpiry'
import type { ModuleDefinition } from './plans'

const props = defineProps<{ module?: ModuleDefinition }>()
const label = computed(() => expiryLabel(props.module?.expires_at, props.module?.available === false))
</script>

<template>
  <time v-if="label" class="module-expiry" :class="{ expired: module?.available === false }"
        :datetime="module?.expires_at || undefined" :title="module?.expires_at || undefined">{{ label }}</time>
</template>

<style scoped>
.module-expiry {
  display: inline-block;
  margin-inline: .35em;
  padding: .1em .55em;
  border-radius: .45em;
  font-weight: 500;
  line-height: 1.5;
  font-size: 12px;
  white-space: nowrap;
  color: var(--primary, #147a61);
  background: color-mix(in srgb, currentColor 10%, transparent);
}
.expired { color: var(--muted) }
</style>
