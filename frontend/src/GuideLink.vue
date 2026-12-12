<script setup lang="ts">
import { ArrowUpRight } from 'lucide-vue-next'
defineProps<{ href: string }>()
</script>
<template>
  <a class="guide-link" :href="href" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">
    <slot/><ArrowUpRight :size="13" aria-hidden="true"/>
  </a>
</template>
<style scoped>
.guide-link {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  min-height: 28px;
  font-size: 13px;
  color: var(--accent);
  text-decoration: none;
  white-space: nowrap;
}
.guide-link:hover { text-decoration: underline; }
.guide-link:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
</style>
