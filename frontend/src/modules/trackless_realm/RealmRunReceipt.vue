<script setup lang="ts">
import { computed } from 'vue'
import { laneNames, type Lane, type RealmPreview } from './settings'

type Receipt = {
  route?: 'permanent' | 'limited'
  season?: string
  station?: number
  record_before?: number | null
  record_after?: number | null
  ticket_total?: number[]
  completed_stations?: {station: number; stars: number}[]
  open_lanes?: Lane[]
  verified_presets?: number[]
  parties?: RealmPreview['parties']
  supplies?: RealmPreview['supplies']
  pending_action?: boolean
  world_verified?: boolean
  feathers_spent?: number
  claim_submitted?: boolean
  record_overwritten?: boolean
}
const props = defineProps<{details: Receipt}>()
const rows = computed(() => (props.details.open_lanes ?? []).map(lane => ({
  name:laneNames[lane], team:props.details.parties?.teams?.[lane], buff:props.details.supplies?.picks?.[lane],
})))
const flags = computed(() => {
  const d = props.details
  return [
    d.feathers_spent != null && '实耗 '+d.feathers_spent+' 幽翎羽',
    d.record_overwritten === false && '未覆盖成绩',
    d.claim_submitted === false && '未领奖',
    d.world_verified && '已核实返回大世界',
  ].filter(Boolean).join(' · ')
})
</script>

<template>
  <section class="receipt" aria-label="轨外之境回执">
    <strong v-if="details.pending_action" role="alert">上次操作待核对，暂停重复提交。</strong>
    <div v-if="details.season" class="summary">
      <b>{{ details.season }}</b>
      <span v-if="details.station">第 {{ details.station }} 站</span>
      <span v-if="details.record_before!=null">
        印鉴 {{ details.record_before }}<template v-if="details.record_after!=null"> → {{ details.record_after }}</template> / 3
      </span>
      <span v-if="details.ticket_total?.length===2">入站前全线 {{ details.ticket_total.join(' / ') }}</span>
    </div>
    <div v-if="details.completed_stations && details.completed_stations.length>1" class="summary">
      <span v-for="result in details.completed_stations" :key="result.station">第 {{ result.station }} 站 · {{ result.stars }}/3</span>
    </div>
    <div v-if="flags">{{ flags }}</div>
    <div v-for="message in details.parties?.warnings" :key="message">{{ message }}</div>
    <details v-for="row in rows" :key="row.name">
      <summary>{{ row.name }} · {{ row.team?.members.join('、') || '未配齐' }}</summary>
      <template v-if="row.team">
        <div>{{ row.team.unchanged ? '保留原队' : row.team.preset ? '计划套用第 '+row.team.preset+' 队' : '需先手动编队' }}
          <span v-if="row.team.main"> · 主输出 {{ row.team.main }}</span>
          <span v-if="row.team.preset && details.verified_presets?.includes(row.team.preset)"> · 四槽头像已核对</span>
        </div>
        <div v-for="line in row.team.rotation.summary_lines" :key="line">{{ line }}</div>
      </template>
      <template v-if="row.buff">
        <div>补给建议 · {{ row.buff.selected || '保留现状' }} · 预计 {{ row.buff.cost }} 幽翎羽</div>
        <div v-for="reason in row.buff.reasons" :key="reason">{{ reason }}</div>
      </template>
    </details>
  </section>
</template>

<style scoped>
.receipt{display:grid;gap:6px;margin:8px 0 12px;color:var(--text-secondary);font-size:13px;line-height:1.6;overflow-wrap:anywhere}
.summary{display:flex;align-items:baseline;gap:4px 14px;flex-wrap:wrap}
.receipt b{color:var(--text)}
.receipt strong{color:var(--warning, #b45a06)}
.receipt summary{cursor:pointer;color:var(--accent)}
.receipt details>div{margin:3px 0 0 12px;color:var(--muted)}
</style>
