<script setup lang="ts">
import { computed } from 'vue'
import { timeLabel } from './api'
const props=defineProps<{reading?:Record<string,any>|null}>()
const eta=computed(()=>{
  const r=props.reading
  if(!r?.full_at)return '待读取'
  if(r.value>=r.capacity)return '已回满'
  const minutes=Math.ceil((Date.parse(r.full_at)-Date.now())/60000)
  return minutes<=0?'预计已回满':'约 '+(minutes>=60?Math.floor(minutes/60)+' 小时 ':'')+(minutes%60?minutes%60+' 分钟':'')+'后满'
})
</script>
<template>
  <div class="stamina-line">
    <div><b>本性像素 {{ reading ? reading.value+'/'+reading.capacity : '待读取' }}</b>
      <span v-if="reading">{{eta}}</span></div>
    <template v-if="reading">
      <div class="meter"><i :style="{width:Math.min(100,100*reading.value/reading.capacity)+'%'}"/></div>
      <small>最近读取 {{ timeLabel(reading.observed_at) }}</small>
    </template>
  </div>
</template>
<style scoped>
.stamina-line{display:grid;gap:6px;font-size:13px;padding:10px 0}
.stamina-line>div{display:flex;gap:5px;flex-wrap:wrap;justify-content:space-between}
span{color:var(--accent)}small{color:var(--muted)}
.meter{height:5px;border-radius:6px;background:var(--border);overflow:hidden}
i{background:var(--accent)}
</style>