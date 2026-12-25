<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NTag } from 'naive-ui'

type Counts = Record<string, number>
type ModuleRecord = { name: string; outcomes: Counts; confirmed: Counts }
type Day = {
  game_date: string
  stamina_spent?: number
  stamina_claims?: number
  modules?: Record<string, ModuleRecord>
  bagel?: Counts | null
}

const props = defineProps<{
  days: Day[]
  today: string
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
  Object.entries(day.value?.modules ?? {}).sort(([, a], [, b]) => a.name.localeCompare(b.name, 'zh-CN')),
)
const bagelMetrics = { photos: '拍照', published: '发帖', interacted: '互动帖子', like: '点赞', favorite: '收藏', follow: '关注', comment: '评论' }
const metricLabels: Record<string, string> = {
  pearls_claimed: '领取珠数',
  dispatched: '派遣订单',
  settled_visible: '结算订单',
  matches: '已打场次',
  wins: '胜场',
  rounds: '备战回合',
  stage_reached: '最高回合',
  spent: '竞价总支出',
  won_matches: '中标局数',
  red_acquired: '获得红品',
  net_income: '竞价净收益',
  cash_change: '可用余额变化',
  inventory_value: '未出售藏品价值',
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
          <tr v-for="[kind, item] in modules" :key="kind">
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
              <span v-if="kind === 'stamina' && day.stamina_claims">消耗 {{ day.stamina_spent }} 体力 · 领奖 {{ day.stamina_claims }} 次</span>
              <template v-else-if="!Object.keys(item.confirmed).length">—</template>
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
</style>
