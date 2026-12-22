<script setup lang="ts">
import { computed } from 'vue'
import { session } from './wsClient'

const marks = computed(() => [...session.shapes, ...session.hits])
</script>

<template>
  <svg class="overlay" viewBox="0 0 1920 1080" preserveAspectRatio="none" aria-label="画面标注">
    <rect v-if="session.roi" :x="session.roi[0]*1920" :y="session.roi[1]*1080"
      :width="session.roi[2]*1920" :height="session.roi[3]*1080" fill="#419af01a"
      stroke="#419af0" stroke-dasharray="6 3" stroke-width="2" vector-effect="non-scaling-stroke" />
    <g v-for="({box, label, text, score, crosshair}, i) in marks" :key="i">
      <g v-if="crosshair" :transform="`translate(${(box[0]+box[2]/2)*1920} ${(box[1]+box[3]/2)*1080})`"
        stroke="#7dddc8" stroke-width="3" fill="none">
        <circle r="18" /><path d="M-30 0H30M0 -30V30" />
      </g>
      <rect v-else :x="box[0]*1920" :y="box[1]*1080" :width="box[2]*1920" :height="box[3]*1080"
        stroke="#dd7e32" stroke-width="2" vector-effect="non-scaling-stroke" fill="none" />
      <text :x="Math.min(1640, box[0]*1920)" :y="Math.max(28, box[1]*1080-7)">
        {{ label || text || `匹配 ${i+1}` }} {{ score?.toFixed(3) }}
      </text>
    </g>
    <text v-if="session.offer" :x="session.offer.x*1920" :y="session.offer.y*1080" text-anchor="middle">
      {{ session.offer.label }} · {{ session.offer.cost }} 体力（模拟）
    </text>
  </svg>
</template>

<style scoped>
.overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none }
text { font: 600 26px system-ui; fill: white; stroke: #101721; stroke-width: 6; paint-order: stroke }
</style>
