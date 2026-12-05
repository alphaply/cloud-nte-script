<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NSelect } from 'naive-ui'

type Counts = Record<string, number>
type Patrol = { completed: number; materials: Counts; unread: number; audited_rows: number }
type ModuleRecord = { name: string; outcomes: Counts; confirmed: Counts }
type Day = {
  game_date: string
  material_drops?: Counts
  patrols?: { v1?: Patrol; v2?: Patrol }
  modules?: Record<string, ModuleRecord>
  bagel?: Counts | null
}
const props = defineProps<{ days: Day[]; today: string }>()
const dates = computed(() => props.days.filter(d => d.game_date <= props.today).slice().reverse())
const selected = ref('')
watch(dates, items => {
  if (!items.some(d => d.game_date === selected.value)) selected.value = items[0]?.game_date ?? ''
}, { immediate: true })
const day = computed(() => dates.value.find(d => d.game_date === selected.value))
const options = computed(() => dates.value.map(d => ({ label: d.game_date, value: d.game_date })))
const modules = computed(() => Object.values(day.value?.modules ?? {}).sort((a,b) => a.name.localeCompare(b.name,'zh-CN')))
const materials = computed(() => Object.entries(day.value?.material_drops ?? {}).sort((a,b) => b[1]-a[1] || a[0].localeCompare(b[0],'zh-CN')))
const patrols = computed(() => day.value?.patrols ?? {})
const bagelMetrics = { photos:'拍照', published:'发帖', interacted:'互动帖子', like:'点赞', follow:'关注', comment:'评论' }
const metricLabels: Record<string,string> = { pearls_claimed:'领取珠数', dispatched:'派遣订单', settled_visible:'结算订单', matches:'已打场次', reward_batches:'领奖批次', observed_pending:'提取前营收' }
const statusLabels: Record<string,string> = {succeeded:'完成',partial:'部分完成',failed:'失败',skipped:'跳过',cancelled:'取消',waiting_login:'等待登录',waiting_user:'等待处理'}
const unread = computed(() => (patrols.value.v1?.unread ?? 0) + (patrols.value.v2?.unread ?? 0))
const audits = computed(() => (patrols.value.v1?.audited_rows ?? 0) + (patrols.value.v2?.audited_rows ?? 0))
</script>

<template>
  <section v-if="day" class="day-activity">
    <div class="section-title"><h3>每日模块记录</h3><NSelect v-model:value="selected" :options="options" aria-label="记录日期" class="day-select"/></div>
    <div v-if="modules.length" class="table-wrap"><table>
      <thead><tr><th>模块</th><th>执行结果</th><th>已核对数据</th></tr></thead>
      <tbody><tr v-for="item in modules" :key="item.name"><td>{{ item.name }}</td>
        <td><span v-for="(count,status) in item.outcomes" :key="status" class="entry">{{ statusLabels[status] ?? status }} {{ count }} 次</span></td>
        <td><span v-for="(value,key) in item.confirmed" :key="key" class="entry">{{ metricLabels[key] ?? key }} {{ value.toLocaleString('zh-CN') }}</span><template v-if="!Object.keys(item.confirmed).length">—</template></td>
      </tr></tbody></table></div>
    <p v-else class="helper">当天尚无模块执行回执。</p>
    <template v-if="day.bagel">
      <h4>呗果日常</h4><dl class="bagel-counts">
        <div v-for="(label,key) in bagelMetrics" :key="key"><dt>{{ label }}</dt><dd>{{ day.bagel[key] ?? 0 }}</dd></div>
      </dl>
    </template>
    <template v-if="patrols.v1 || patrols.v2 || materials.length">
      <h4>锄地材料</h4>
      <p class="helper"><span v-if="patrols.v1" class="entry">普通版完整巡线 {{ patrols.v1.completed }} 轮</span><span v-if="patrols.v2" class="entry">警车版完整巡线 {{ patrols.v2.completed }} 轮</span><span v-if="unread" class="entry">数量未读 {{ unread }} 行</span><span v-if="audits">录像校正 {{ audits }} 行</span></p>
      <div v-if="materials.length" class="table-wrap"><table class="material-table">
        <thead><tr><th>材料</th><th>普通版</th><th>警车版</th><th>当日合计</th></tr></thead>
        <tbody><tr v-for="[name,total] in materials" :key="name"><td>{{ name }}</td><td>{{ patrols.v1?.materials[name]?.toLocaleString('zh-CN') ?? '—' }}</td><td>{{ patrols.v2?.materials[name]?.toLocaleString('zh-CN') ?? '—' }}</td><td>{{ total.toLocaleString('zh-CN') }}</td></tr></tbody>
      </table></div>
      <p v-else class="helper">当天巡线尚无已确认的掉落。</p>
    </template>
  </section>
</template>

<style scoped>
.day-activity{border-top:1px solid var(--border);margin-top:20px;padding-top:18px}
.day-select{width:162px}.day-activity h3,.day-activity h4{margin:0}.day-activity h4{margin-top:20px}
.entry{display:inline-block;margin-right:12px;white-space:nowrap}.day-activity .helper{margin:8px 0}
.material-table td:not(:first-child),.material-table th:not(:first-child){text-align:right;font-variant-numeric:tabular-nums}
.bagel-counts{display:flex;gap:8px 24px;flex-wrap:wrap;margin:8px 0}.bagel-counts div{display:flex;gap:6px;align-items:baseline}.bagel-counts dt{color:var(--muted)}.bagel-counts dd{margin:0;font-weight:600}
</style>
