<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ text: string }>()
// Only support emphasis. Model output, URLs and tags stay inert text.
const parts = computed(() => props.text.split(/\*\*([^*\n]{1,240})\*\*/g))
</script>

<template>
  <template v-for="(part, index) in parts" :key="index"><strong v-if="index % 2">{{ part }}</strong><template v-else>{{ part }}</template></template>
</template>
