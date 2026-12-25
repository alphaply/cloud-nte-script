<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { timeLabel, type Account } from './api'
import { estimateStamina } from './staminaBalance'

const props = defineProps<{ reading?: Account['stamina'] }>()
const now = ref(Date.now())
const balance = computed(() => estimateStamina(props.reading, now.value))
function updateClock() { now.value = Date.now() }
watch(() => props.reading?.observed_at, updateClock)
let timer: ReturnType<typeof setInterval>
onMounted(() => {
  timer = setInterval(updateClock, 30_000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>
<template>
  <div class="stamina-line">
    <template v-if="balance">
      <div>
        <b>本性像素 {{ balance.current == null ? '读数 ' + balance.value : '约 ' + balance.current }}/{{ balance.capacity }}</b>
        <span>{{ balance.eta }}</span>
      </div>
      <div class="meter"><i :style="{ width: Math.min(100, 100 * (balance.current ?? balance.value) / balance.capacity) + '%' }"/></div>
      <small>最近读取 {{ balance.value }}/{{ balance.capacity }} · {{ timeLabel(balance.observedAt) }}</small>
    </template>
    <b v-else>本性像素 待读取</b>
  </div>
</template>
<style scoped>
.stamina-line{display:grid;gap:6px;font-size:13px;padding:10px 0}
.stamina-line>div{display:flex;gap:5px;flex-wrap:wrap;justify-content:space-between}
span{color:var(--accent)}small{color:var(--muted)}
.meter{height:5px;border-radius:6px;background:var(--border);overflow:hidden}
i{background:var(--accent)}
</style>
