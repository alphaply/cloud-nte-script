<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { materialRows, type PatrolDay, type PatrolMode } from './patrolStats'
import { fallbackStaminaIcon, lookupItemIcon, staminaIconUrl, type CatalogEntry, type CatalogMaterial } from './staminaIcons'

const props = defineProps<{
  days: PatrolDay[]
  today: string
  materialIndex?: Map<string, { material: CatalogMaterial; entry: CatalogEntry }>
}>()
const labels = { v1: '普通版', v2: '警车版' } as const
const modes = Object.keys(labels) as PatrolMode[]
const date = ref('')
const mode = ref<PatrolMode | 'all'>('all')
const days = computed(() => props.days.filter(item => item.game_date <= props.today))
const availableModes = computed(() => modes.filter(key => days.value.some(item => item.patrols?.[key])))
watch(days, items => {
  if (!items.some(item => item.game_date === date.value)) date.value = items.at(-1)?.game_date ?? ''
}, { immediate: true })
watch(availableModes, items => {
  if (mode.value !== 'all' && (items.length < 2 || !items.includes(mode.value))) mode.value = 'all'
})
const day = computed(() => days.value.find(item => item.game_date === date.value))
const patrols = computed(() => modes.flatMap(key => {
  const record = day.value?.patrols?.[key]
  return record && (mode.value === 'all' || mode.value === key) ? [{ key, record }] : []
}))
const rows = computed(() => materialRows(days.value, date.value, mode.value))
const unread = computed(() => patrols.value.reduce((sum, item) => sum + item.record.unread, 0))
const audited = computed(() => patrols.value.reduce((sum, item) => sum + item.record.audited_rows, 0))
</script>

<template>
  <div class="patrol-filters">
    <label>游戏日
      <select v-model="date" aria-label="素材游戏日">
        <option v-for="item in days" :key="item.game_date" :value="item.game_date">
          {{ item.game_date }}{{ item.game_date === today ? ' · 今日' : '' }}
        </option>
      </select>
    </label>
    <label v-if="availableModes.length > 1">巡线版本
      <select v-model="mode" aria-label="巡线版本">
        <option value="all">全部</option>
        <option v-for="key in availableModes" :key="key" :value="key">{{ labels[key] }}</option>
      </select>
    </label>
  </div>

  <section class="patrol-layout">
    <div class="materials">
      <table v-if="rows.length" aria-label="锄大地素材数量">
        <thead><tr><th scope="col">素材</th><th scope="col">{{ date.slice(5) }} 实收</th><th scope="col">周合计</th></tr></thead>
        <tbody>
          <tr v-for="row in rows" :key="row.name">
            <th scope="row"><span class="material-name">
              <img v-if="lookupItemIcon(row.name, materialIndex)" alt="" loading="lazy"
                   :src="staminaIconUrl(lookupItemIcon(row.name, materialIndex))" @error="fallbackStaminaIcon">
              {{ row.name }}
            </span></th>
            <td><strong v-if="row.day !== null">{{ row.day.toLocaleString('zh-CN') }}</strong><span v-else aria-label="当日无记录">—</span></td>
            <td>{{ row.total.toLocaleString('zh-CN') }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else class="helper">所选周还没有已确认的素材掉落。</p>
    </div>
    <aside class="patrol-log" aria-label="所选游戏日巡线进度">
      <h3>当日巡线</h3>
      <p v-if="!patrols.length" class="helper">当天没有巡线记录。</p>
      <section v-for="{ key, record } in patrols" :key="key">
        <h4>{{ labels[key] }}</h4>
        <ol v-if="record.rounds?.length">
          <li v-for="(round, i) in record.rounds" :key="i">
            <div class="round-line">
              <span>第 {{ i + 1 }} 轮</span>
              <strong v-if="round.visited != null">
                {{ round.visited }}<template v-if="round.total != null"> / {{ round.total }}</template> {{ key === 'v2' ? '段' : '处' }}
              </strong>
            </div>
            <span v-if="round.finished === 'route'" class="round-note">已巡完全程</span>
            <span v-else-if="round.finished === 'targets'" class="round-note">已达素材目标</span>
            <span v-else-if="round.last_stop" class="round-note">已到{{ round.last_stop }}</span>
            <span v-else class="round-note">尚无到点回执</span>
          </li>
        </ol>
        <p v-else class="helper">完整巡线 {{ record.completed }} 轮</p>
      </section>
      <p v-if="unread || audited" class="helper">
        <span v-if="unread">数量未读 {{ unread }} 行</span>
        <span v-if="unread && audited"> · </span><span v-if="audited">录像校正 {{ audited }} 行</span>
      </p>
    </aside>
  </section>
</template>

<style scoped>
.patrol-filters, .patrol-filters label, .material-name, .round-line { display: flex; align-items: center; gap: 9px; }
.patrol-filters { flex-wrap: wrap; gap: 16px; }
.patrol-filters label, .patrol-log h4, .round-note { font-size: 13px; color: var(--muted); }
.patrol-filters select { font: inherit; color: var(--text); background: var(--surface); border: 1px solid var(--border-strong); border-radius: 6px; padding: 5px 8px; }
.patrol-layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(170px, 24%); align-items: start; gap: 24px; }
.materials table { width: 100%; min-width: 0; border-collapse: collapse; font-variant-numeric: tabular-nums; }
.materials td, .materials th { padding: 8px 12px; text-align: right; border-bottom: 1px solid var(--border); }
.materials thead th { background: var(--surface-muted); color: var(--muted); font-size: 12px; }
.materials th:first-child { text-align: left; }
.materials tbody th { color: var(--text); font-weight: 500; }
.materials td { white-space: nowrap; }
.material-name img { width: 26px; height: 26px; object-fit: contain; }
.patrol-log { padding-left: 20px; border-left: 1px solid var(--border); }
.patrol-log h3, .patrol-log h4, .patrol-log p { margin: 0 0 8px; }
.patrol-log h3 { font-size: 15px; }
.patrol-log section + section { margin-top: 12px; }
.patrol-log ol { list-style: none; margin: 0; padding: 0; }
.patrol-log li { padding: 6px 0; }
.round-line { justify-content: space-between; font-size: 13px; }
.round-line strong { color: var(--accent); font-variant-numeric: tabular-nums; }
@media (max-width: 760px) {
  .patrol-layout { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .patrol-log { grid-row: 1; padding: 0 0 8px; border-left: 0; border-bottom: 1px solid var(--border); }
  .patrol-log section { display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 8px; }
  .patrol-log h3, .patrol-log h4 { display: inline-block; margin-right: 8px; }
  .patrol-log h3, .patrol-log h4, .patrol-log p { margin-bottom: 2px; }
  .patrol-log li, .round-line { display: flex; flex-wrap: wrap; justify-content: start; gap: 8px; }
  .materials td, .materials th { padding: 7px 6px; }
}
</style>
