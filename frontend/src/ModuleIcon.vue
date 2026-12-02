<script setup lang="ts">
import { computed } from 'vue'
import { moduleIcon } from './moduleIcons'

const props = defineProps<{ kind: string }>()
const icon = computed(() => moduleIcon(props.kind))
</script>

<template>
  <span class="module-icon" :class="icon.tone" aria-hidden="true">
    <component :is="icon.glyph" :size="18" :stroke-width="1.9" focusable="false" />
  </span>
</template>

<style scoped>
.module-icon {
  --ink: #536579;
  --ink-dark: #bfcede;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  color: var(--ink);
  color: light-dark(var(--ink), var(--ink-dark));
  background-color: color-mix(in srgb, currentColor 12%, var(--surface));
  pointer-events: none;
}
.blue   { --ink: #265fa2; --ink-dark: #93c5fd; }
.teal   { --ink: #087566; --ink-dark: #6ee7c4; }
.amber  { --ink: #985508; --ink-dark: #f9c875; }
.rose   { --ink: #a13861; --ink-dark: #f5a4c1; }
.violet { --ink: #7046a5; --ink-dark: #cbb1fb; }
</style>
