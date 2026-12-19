<script setup lang="ts">
import { ref } from 'vue'

defineProps<{ label?: string }>()
const open = ref(false)
</script>

<template>
  <details v-if="label" @toggle="open = ($event.currentTarget as HTMLDetailsElement).open">
    <summary>{{ label }}</summary>
    <slot v-if="open"/>
  </details>
  <div v-else><slot/></div>
</template>

<style scoped>
summary { cursor: pointer; color: var(--accent); }
</style>
