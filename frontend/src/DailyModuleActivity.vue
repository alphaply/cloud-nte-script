<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NTag } from 'naive-ui'
import { fallbackStaminaIcon, lookupItemIcon, staminaIconUrl, type CatalogEntry, type CatalogMaterial } from './staminaIcons'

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

const props = defineProps<{
  days: Day[]
  today: string
  materialIndex?: Map<string, { material: CatalogMaterial; entry: CatalogEntry }>
}>()

const dates = computed(() => props.days.filter(d => d.game_date <= props.today).slice().reverse())
const selected = ref('')
watch(
  dates,
  items => {
    if (!items.some(d => d.game_date === selected.value)) selected.value = items[0]?.game_date ?? ''
  },
  { immediate: true },
)
const day = computed(() => dates.value.find(d => d.game_date === selected.value))
const modules = computed(() =>
  Object.values(day.value?.modules ?? {}).sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')),
)
const materials = computed(() =>
  Object.entries(day.value?.material_drops ?? {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN')),
)
const patrols = computed(() => day.value?.patrols ?? {})
const bagelMetrics = { photos: '拍照', published: '发帖', interacted: '互动帖子', like: '点赞', follow: '关注', comment: '评论' }
const metricLabels: Record<string, string> = {
  pearls_claimed: '领取珠数',
  dispatched: '派遣订单',
  settled_visible: '结算订单',
  matches: '已打场次',
  reward_batches: '领奖批次',
  observed_pending: '提取前营收',
}
const statusLabels: Record<string, string> = {
  succeeded: '完成',
  partial: '部分完成',
  failed: '失败',
  skipped: '跳过',
  cancelled: '取消',
  waiting_login: '等待登录',
  waiting_user: '等待处理',
}
function statusType(status: string): 'success' | 'warning' | 'error' | 'default' {
  if (status === 'succeeded') return 'success'
  if (status === 'partial' || status === 'waiting_login' || status === 'waiting_user') return 'warning'
  if (status === 'failed') return 'error'
  return 'default'
}
function shortDate(dateStr: string): string {
  return dateStr.length >= 10 ? dateStr.slice(5) : dateStr
}
const unread = computed(() => (patrols.value.v1?.unread ?? 0) + (patrols.value.v2?.unread ?? 0))
const audits = computed(() => (patrols.value.v1?.audited_rows ?? 0) + (patrols.value.v2?.audited_rows ?? 0))
</script>

<template>
  <section v-if="day" class="day-activity">
    <div class="date-pills" role="group" aria-label="记录日期">
      <button
        v-for="item in dates"
        :key="item.game_date"
        type="button"
        class="date-pill"
        :aria-pressed="selected === item.game_date"
        @click="selected = item.game_date"
      >
        {{ shortDate(item.game_date) }}
        <span v-if="item.game_date === today">今日</span>
      </button>
    </div>

    <div v-if="modules.length" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>模块</th>
            <th>执行结果</th>
            <th>已核对数据</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in modules" :key="item.name">
            <td><strong>{{ item.name }}</strong></td>
            <td>
              <div class="tag-row">
                <NTag
                  v-for="(count, status) in item.outcomes"
                  :key="status"
                  size="tiny"
                  :bordered="false"
                  :type="statusType(String(status))"
                >
                  {{ statusLabels[status] ?? status }} {{ count }} 次
                </NTag>
              </div>
            </td>
            <td>
              <span v-for="(value, key) in item.confirmed" :key="key" class="entry">
                {{ metricLabels[key] ?? key }} <b>{{ value.toLocaleString('zh-CN') }}</b>
              </span>
              <template v-if="!Object.keys(item.confirmed).length">—</template>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="helper">当天尚无模块执行回执。</p>

    <div v-if="day.bagel" class="sub-card">
      <h4>呗果日常</h4>
      <dl class="bagel-counts">
        <div v-for="(label, key) in bagelMetrics" :key="key">
          <dt>{{ label }}</dt>
          <dd>{{ day.bagel[key] ?? 0 }}</dd>
        </div>
      </dl>
    </div>

    <div v-if="patrols.v1 || patrols.v2 || materials.length" class="sub-card">
      <div class="sub-card-head">
        <h4>锄地材料</h4>
        <p class="helper" style="margin:0">
          <span v-if="patrols.v1" class="entry">普通版完整巡线 {{ patrols.v1.completed }} 轮</span>
          <span v-if="patrols.v2" class="entry">警车版完整巡线 {{ patrols.v2.completed }} 轮</span>
          <span v-if="unread" class="entry">数量未读 {{ unread }} 行</span>
          <span v-if="audits" class="entry">录像校正 {{ audits }} 行</span>
        </p>
      </div>
      <div v-if="materials.length" class="table-wrap">
        <table class="material-table">
          <thead>
            <tr>
              <th>材料</th>
              <th>普通版</th>
              <th>警车版</th>
              <th>当日合计</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="[name, total] in materials" :key="name">
              <td>
                <span class="mat-name-cell">
                  <img
                    v-if="lookupItemIcon(name, materialIndex)"
                    class="mat-mini-icon"
                    :src="staminaIconUrl(lookupItemIcon(name, materialIndex))"
                    :alt="name"
                    @error="fallbackStaminaIcon"
                  />
                  <span v-else class="mat-mini-placeholder" aria-hidden="true" />
                  {{ name }}
                </span>
              </td>
              <td>{{ patrols.v1?.materials[name]?.toLocaleString('zh-CN') ?? '—' }}</td>
              <td>{{ patrols.v2?.materials[name]?.toLocaleString('zh-CN') ?? '—' }}</td>
              <td><strong>{{ total.toLocaleString('zh-CN') }}</strong></td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="helper">当天巡线尚无已确认的掉落。</p>
    </div>
  </section>
</template>

<style scoped>
.day-activity {
  display: grid;
  gap: 16px;
}
.date-pills {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.date-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-secondary);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}
.date-pill span {
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
}
.date-pill[aria-pressed='true'] {
  background: var(--accent);
  border-color: var(--accent);
  color: #ffffff;
  font-weight: 600;
}
.date-pill[aria-pressed='true'] span {
  color: #ffffff;
}
.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.entry {
  display: inline-block;
  margin-right: 12px;
  white-space: nowrap;
}
.sub-card {
  padding: 14px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface-muted);
  display: grid;
  gap: 10px;
}
.sub-card h4 {
  margin: 0;
  font-size: 13.5px;
}
.sub-card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.bagel-counts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 10px;
  margin: 0;
}
.bagel-counts > div {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  display: flex;
  justify-content: space-between;
  align-items: baseline;
}
.bagel-counts dt {
  font-size: 12px;
  color: var(--muted);
}
.bagel-counts dd {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.material-table td:not(:first-child),
.material-table th:not(:first-child) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.mat-name-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.mat-mini-icon {
  width: 22px;
  height: 22px;
  object-fit: contain;
  border-radius: 4px;
  flex: none;
}
.mat-mini-placeholder {
  width: 22px;
  height: 22px;
  border-radius: 4px;
  border: 1px dashed var(--border-strong);
  background: var(--surface);
  flex: none;
}
</style>
