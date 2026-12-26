<script setup lang="ts">
import { computed } from 'vue'
import { displaySlots, laneNames, type Lane, type RealmPreview } from './settings'

type Receipt = {
  route?: 'permanent' | 'limited'
  season?: string
  station?: number
  record_before?: number | null
  record_after?: number | null
  ticket_total?: (number|null)[]
  completed_stations?: {station: number; stars: number}[]
  team_mode?: 'game'|'custom'
  buff_mode?: 'skip'|'preferences'
  attempts?: {station:number; attempt:number; stars?:number|null; retained?:number; seconds_left?:number; defeated_lane?:Lane}[]
  lane_results?: {station:number; attempt:number; lane:Lane; members:string[]; waves:number|null; seconds_left?:number|null; elapsed:number; supply_slot?:string; supply_name?:string|null; stars?:number|null; record_seconds?:number|null; original_seconds?:number|null; retained_seconds?:number|null}[]
  protected_stations?: Record<string,number>
  open_lanes?: Lane[]
  verified_presets?: number[]
  parties?: RealmPreview['parties']
  supplies?: RealmPreview['supplies']
  world_verified?: boolean
  feathers_spent?: number
  claim_submitted?: boolean
  record_overwritten?: boolean
}
const props = defineProps<{details: Receipt}>()
const rows = computed(() => (props.details.open_lanes ?? []).map(lane => ({
  name:laneNames[lane], team:props.details.parties?.teams?.[lane], buff:props.details.supplies?.picks?.[lane],
})))
const clock = (seconds: number) => [Math.floor(seconds / 60), seconds % 60].map(n=>String(n).padStart(2,'0')).join(':')
const flags = computed(() => {
  const d = props.details
  return [
    d.feathers_spent != null && '实耗 '+d.feathers_spent+' 幽翎羽',
    d.record_overwritten === false && '未覆盖成绩',
    d.record_overwritten === true && '已保存更高印鉴',
    d.claim_submitted === false && '未领奖',
    d.world_verified && '已核实返回大世界',
  ].filter(Boolean).join(' · ')
})
</script>

<template>
  <section class="receipt" aria-label="轨外之境回执">
    <div v-if="details.season" class="summary">
      <b>{{ details.season }}</b>
      <span v-if="details.station">第 {{ details.station }} 站</span>
      <span v-if="details.record_before!=null">
        印鉴 {{ details.record_before }}<template v-if="details.record_after!=null"> → {{ details.record_after }}</template> / 3
      </span>
      <span v-if="details.ticket_total?.length===2 && details.ticket_total[0]!=null">入站前全线 {{ details.ticket_total.join(' / ') }}</span>
    </div>
    <div v-if="details.completed_stations && details.completed_stations.length>1" class="summary">
      <span v-for="result in details.completed_stations" :key="result.station">第 {{ result.station }} 站 · 票面 {{ result.stars }}/3</span>
    </div>
    <div v-if="flags">{{ flags }}</div>
    <div v-if="details.team_mode || details.buff_mode" class="summary">
      <span>{{ details.team_mode==='custom'?'WebUI 自定义配队':'沿用游戏内原队' }}</span>
      <span>{{ details.buff_mode==='preferences'?'按偏好选 Buff':'不加 Buff · 跳过补给站' }}</span>
    </div>
    <div v-for="a in details.attempts" :key="a.station+'-'+a.attempt+'-'+(a.defeated_lane ?? 'result')">
      第 {{ a.station }} 站 · 第 {{ a.attempt }} 次 ·
      <template v-if="a.defeated_lane">{{ laneNames[a.defeated_lane] }}未通关，已跳过</template>
      <template v-else-if="a.stars==null">本次印鉴未读清，保留原成绩</template>
      <template v-else>本次 {{ a.stars }}/3 · 保留 {{ a.retained }}/3</template>
      <template v-if="a.seconds_left!=null"> · 结算剩余 {{ clock(a.seconds_left) }}</template>
    </div>
    <details v-if="details.lane_results?.length">
      <summary>分路战况 · 共 {{ details.lane_results.length }} 路</summary>
      <div v-for="r in details.lane_results" :key="r.station+'-'+r.attempt+'-'+r.lane">
        第 {{ r.station }} 站 · 第 {{ r.attempt }} 次 · {{ laneNames[r.lane] }} ·
        <template v-if="r.waves!=null">{{ r.waves }} 波 · 实战约 {{ Math.round(r.elapsed) }} 秒</template>
        <template v-else>从结算页继续</template>
        <template v-if="r.record_seconds!=null">
          · 分路 {{ r.stars }}/3 · 本次 {{ clock(r.record_seconds) }}
          <template v-if="r.seconds_left!=null"> · 结算剩余 {{ clock(r.seconds_left) }}</template>
          <div>原记录 {{ r.original_seconds==null?'无':clock(r.original_seconds) }} · 保留 {{ r.retained_seconds==null?'无':clock(r.retained_seconds) }}</div>
        </template>
        <template v-else-if="r.stars===null"> · 结算未读清，保留原成绩</template>
        <template v-else-if="r.seconds_left!=null"> · 最后读到剩余 {{ r.seconds_left }} 秒</template>
        <div>{{ displaySlots(r.members.join('、')) }}
          <template v-if="r.supply_slot==='empty'"> · 空补给位</template>
          <template v-else-if="r.supply_slot==='occupied'"> · {{ r.supply_name || '已装备补给' }}</template>
        </div>
      </div>
    </details>
    <div v-for="(stars,station) in details.protected_stations" :key="station">
      第 {{ station }} 站已有 {{ stars }}/3 印鉴，{{ stars===3?'已满星':'历史回执' }}，已跳过。
    </div>
    <div v-for="message in details.parties?.warnings" :key="message">{{ message }}</div>
    <details v-for="row in rows" :key="row.name">
      <summary>{{ row.name }} · {{ displaySlots(row.team?.members.join('、') || '未配齐') }}</summary>
      <template v-if="row.team">
        <div>{{ row.team.unchanged ? '保留原队' : row.team.preset ? '计划套用第 '+row.team.preset+' 队' : '需先手动编队' }}
          <span v-if="row.team.main"> · 主输出 {{ row.team.main }}</span>
          <span v-if="row.team.preset && details.verified_presets?.includes(row.team.preset)"> · 四槽头像已核对</span>
        </div>
        <div v-if="row.team.mismatched_slots?.length">与入站原队不同的槽位 · {{ row.team.mismatched_slots.join('、') }} 号</div>
        <div v-for="line in row.team.rotation.summary_lines" :key="line">{{ displaySlots(line) }}</div>
      </template>
      <template v-if="row.buff && details.buff_mode!=='skip'">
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
