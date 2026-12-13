<script setup lang="ts">
import { ref, watch } from 'vue'
import { NAlert, NEmpty, NSelect, NSpin } from 'naive-ui'
import { api } from './api'
import { auctionModes } from './auction'

type Group = {
  ruleset?: string
  venue: string
  mode: string
  assistant?: string
  tools: string
  matches: number
  wins: number
  active: number
  reviewed: number
  positive_margin: number
  below_value: number
  above_value: number
  bidding_matches: number
  active_win_rate: number | null
  win_rate: number | null
  active_rate: number | null
  cash: number
  net: number
  cash_hour: number | null
  reds: number
  red_hour: number | null
  red_cost: number | null
  payoff: number | null
  inventory: number
  paid: number
  refill: number
  unassigned_refill: number
  worst_decile: number | null
  net_hour: number | null
  duration_mean: number | null
  zero_reward: number
  missed_red: number
  reward: number
  sold: number
  tickets: number
  instruments: number
  seconds: number
}
type Turn = {
  round_no: number
  estimate: number
  visible_red?: number
  visible_gold?: number
  valuation?: number
  planned?: number
  ceiling?: number
  rank?: number
  bid?: number
  verified?: boolean
  reason?: string
  instrument?: string
  rival?: number
  target?: number
  rivals?: Record<string, number>
}
type Recent = {
  ruleset?: string
  ended: number
  venue: string
  mode: string
  field: string
  assistant?: string
  won: boolean
  sale_price: number
  closing?: { round: number; minimum: number; margin: number } | null
  actual_value: number
  lot: string
  instrument_cost: number
  instruments: string[]
  duration: number
  net_income: number
  inventory_value: number
  skip_sent: boolean
  manual_sale?: boolean
  reconciled?: boolean
  aborted?: boolean
  cash_change: number
  red_acquired: number
  visible_red?: number
  red_total?: number
  rounds: Turn[]
  paid: number
  sold: number
  ticket: number
  reward: number
  refill: number
}
type Data = {
  summary: Group
  groups: Group[]
  rounds: {
    round: number
    observed: number
    red_samples: number
    has_red: number
    visible: number | null
    bids: number
    wins: number
  }[]
  pending?: { phase: string; created: number; amount: number; bid_round?: number; bid?: number } | null
  recent: Recent[]
}
const props = defineProps<{
  account: string
  start: number
  end: number
  revision: number
  timezone: string
}>()
const data = ref<Data>()
function strategyLabel(ruleset?: string) {
  if (ruleset === 'pearl-1') return '真珠场分档 1'
  return ruleset?.replace(/^fixed-(\d+)$/, '固定倍率 $1') || '早期测试'
}
const error = ref('')
const mode = ref('')
const options = [{ label: '全部模式', value: '' }, ...auctionModes.filter((m) => m.value !== 'observe')]
const states: Record<string, string> = {
  refill: '补全仪器',
  admission: '报名入场',
  instrument_1: '首轮仪器',
  instrument_2: '第二轮仪器',
  won: '中标扣款',
  sale: '出售回款',
}
const modes: Record<string, string> = Object.fromEntries(auctionModes.map((m) => [m.value, m.label]))
const policy: Record<string, string> = { off: '关闭', stock: '库存', refill: '可补充' }
watch(
  () => [props.account, props.start, props.end, mode.value, props.revision],
  async (next, prev, cleanup) => {
    let active = true
    cleanup(() => (active = false))
    error.value = ''
    if (!prev || next.slice(0, 4).some((v, i) => v !== prev[i])) data.value = undefined
    try {
      const response = await api<Data>(
        '/accounts/' +
          encodeURIComponent(props.account) +
          '/auction-analysis?start=' +
          Math.floor(props.start) +
          '&end=' +
          Math.floor(props.end) +
          (mode.value ? '&mode=' + mode.value : ''),
      )
      if (active) data.value = response
    } catch (e) {
      if (active) error.value = e instanceof Error ? e.message : '竞拍数据读取失败'
    }
  },
  { immediate: true },
)
const n = (num?: number | null, suffix = '') =>
  num == null ? '—' : num.toLocaleString('zh-CN') + suffix
function stamp(ended: number) {
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: props.timezone,
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(ended * 1000)
}
</script>
<template>
  <div class="filter">
    <NSelect v-model:value="mode" :options="options" size="small" aria-label="筛选竞拍模式" />
    <span>{{ mode ? '仅统计此模式已核账的对局' : '按结算时间统计，含单独核实的补全扣款' }}</span>
  </div>
  <NAlert v-if="data?.pending" type="warning" title="当前账号有一局待核账">
    {{ stamp(data.pending.created) }} · {{ states[data.pending.phase] || '上次操作' }}
    {{ n(data.pending.amount)
    }}<template v-if="data.pending.bid">
      · 第 {{ data.pending.bid_round }} 轮申请报价 {{ n(data.pending.bid) }}</template
    >。
    金额待核实，暂不计入统计。若任务已中断，请先核对竞拍历史、余额与库存。系统会暂停新匹配，避免重复扣款。
  </NAlert>
  <NAlert v-if="error" type="error">{{ error }}</NAlert>
  <NSpin v-else-if="!data" />
  <NEmpty
    v-else-if="!data.summary.matches && !data.summary.unassigned_refill"
    class="empty"
    description="所选统计周暂无符合条件的已核账记录"
  />
  <section v-else class="auction-analysis">
    <div class="metrics">
      <article v-if="!data.summary.bidding_matches && data.summary.matches">
        <small>有分红的对局</small>
        <strong
          >{{ data.summary.matches - data.summary.zero_reward }} / {{ data.summary.matches }} 局</strong
        >
        <span>未获得分红 {{ data.summary.zero_reward }} 局</span>
      </article>
      <article v-else-if="data.summary.bidding_matches">
        <small>中标率 · 中标 {{ data.summary.wins }} / 竞拍 {{ data.summary.bidding_matches }} 局</small
        ><strong>{{ n(data.summary.win_rate, '%') }}</strong
        ><span
          >有效报价 {{ data.summary.active }} 局 · 报价后中标率
          {{ n(data.summary.active_win_rate, '%') }}</span
        >
      </article>
      <article>
        <small>金贝铢余额变化</small
        ><strong :class="{ loss: data.summary.cash < 0 }">{{ n(data.summary.cash) }}</strong
        ><span>每小时 {{ n(data.summary.cash_hour) }}</span>
      </article>
      <article v-if="data.summary.bidding_matches">
        <small>红品入库</small><strong>{{ data.summary.reds }} 件</strong
        ><span
          >每小时 {{ n(data.summary.red_hour) }} 件 · 每件净成本 {{ n(data.summary.red_cost) }}</span
        >
      </article>
      <article v-else-if="data.summary.matches">
        <small>平均每局分红</small>
        <strong>{{ n(Math.round(data.summary.reward / data.summary.matches)) }}</strong>
        <span>平均每局耗时 {{ n(data.summary.duration_mean, ' 秒') }}</span>
      </article>
      <article v-if="data.summary.bidding_matches">
        <small>经济净收益</small
        ><strong :class="{ loss: data.summary.net < 0 }">{{ n(data.summary.net) }}</strong
        ><span>盈亏比 {{ n(data.summary.payoff) }} · 库存价值 {{ n(data.summary.inventory) }}</span>
      </article>
    </div>
    <p>
      {{ data.summary.matches }} 局 · {{ Math.ceil(data.summary.seconds / 60) }} 分钟 · 门票
      {{ n(data.summary.tickets) }} · 成交实付 {{ n(data.summary.paid) }} · 补全扣款
      {{ n(data.summary.refill) }} · 出售 {{ n(data.summary.sold) }} · 分红 {{ n(data.summary.reward) }}
    </p>
    <p v-if="data.summary.bidding_matches">
      每小时经济净收益 {{ n(data.summary.net_hour) }} · 最差一成平均收益
      {{ n(data.summary.worst_decile) }} · 仪器消耗 {{ n(data.summary.instruments) }} · 未中标且可见红品
      {{ data.summary.missed_red }} 局
    </p>
    <p v-if="data.summary.unassigned_refill">
      本周有 {{ n(data.summary.unassigned_refill) }} 金贝铢已用于补全，因未开局而单独计入余额变化。
    </p>
    <p v-if="data.summary.below_value || data.summary.above_value">
      已报价但未中标的局里，对手有 {{ data.summary.below_value }} 局低于仓值成交，另有
      {{ data.summary.above_value }}
      局高于仓值成交。成交价差未扣门票和仪器成本，不能据此推算改价后的收益。
    </p>
    <p v-if="data.summary.reviewed">
      {{ data.summary.reviewed }} 局未中标且完整核实了成交轮揭价。其中
      {{ data.summary.positive_margin }} 局按同轮最低中标价计算，仓值能覆盖报价、门票和仪器且有结余。
      试算假定对手报价不变，未计预算限制和放弃的分红，不代表能变现的金额。
    </p>
    <h4>策略对比</h4>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>会场 / 目标</th>
            <th>帮手 / 仪器</th>
            <th>局数</th>
            <th>局均耗时</th>
            <th>有效报价率</th>
            <th>中标率</th>
            <th>经济净收益</th>
            <th>每小时净入账</th>
            <th>每小时经济净收益</th>
            <th>盈亏比</th>
            <th>红品 / 每小时</th>
            <th>对手低于 / 高于仓值成交</th>
            <th>分红</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(g, i) in data.groups" :key="i">
            <td>
              {{ g.venue }} · {{ modes[g.mode] || '旧版竞价' }}
              <small v-if="g.mode === 'profit' || g.mode === 'red'">{{
                strategyLabel(g.ruleset)
              }}</small>
            </td>
            <td>{{ g.assistant || '—' }} · {{ policy[g.tools] }}</td>
            <td>{{ g.matches }}</td>
            <td>{{ n(g.duration_mean, ' 秒') }}</td>
            <td>{{ n(g.active_rate, '%') }}</td>
            <td>{{ n(g.win_rate, '%') }}</td>
            <td>{{ n(g.net) }}</td>
            <td>{{ n(g.cash_hour) }}</td>
            <td>{{ n(g.net_hour) }}</td>
            <td>{{ n(g.payoff) }}</td>
            <td>{{ g.reds }} / {{ n(g.red_hour) }}</td>
            <td>{{ g.bidding_matches ? n(g.below_value) + ' / ' + n(g.above_value) : '—' }}</td>
            <td>
              {{ n(g.reward) }}<span v-if="g.mode === 'dividend'"> · {{ g.zero_reward }} 局为零</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p>
      中标率和有效报价率以竞价模式的已核账局数为分母，包含放弃局。盈亏比为平均盈利除以平均亏损绝对值，按经济净收益统计。缺少数据时显示「—」。
    </p>
    <p>
      余额按实际收支计算。经济净收益包含本次保留藏品的估值，按仪器消耗计价，补全时不重复扣减。可见红品只统计当前画面，同一件跨轮不累加。
    </p>
    <h4 v-if="data.rounds.length">回合表现</h4>
    <div class="turns">
      <article v-for="r in data.rounds" :key="r.round">
        <b>第 {{ r.round }} 轮</b><span>{{ r.wins }} 中标 / {{ r.bids }} 报价</span>
        <progress
          v-if="r.red_samples"
          :max="r.red_samples"
          :value="r.has_red"
          aria-label="可见红品的对局占比"
        />
        <small>见红 {{ r.has_red }} / {{ r.red_samples }} 局 · 平均 {{ n(r.visible) }} 件</small>
      </article>
    </div>
    <h4>最近 {{ data.recent.length }} 局</h4>
    <details v-for="r in data.recent" :key="r.ended">
      <summary>
        {{ stamp(r.ended) }} · {{ r.venue }} · {{ modes[r.mode] || '旧版竞价' }} · {{ r.field }} ·
        {{ r.aborted ? '中途退出' : r.won ? '中标' : '未中标' }} · 余额 {{ n(r.cash_change) }} · 入库
        {{ r.red_acquired }} 红
      </summary>
      <p>
        {{ r.lot }} · {{ r.assistant || '未指定帮手' }} · {{ n(r.duration, ' 秒') }} ·
        {{ r.skip_sent ? '已跳过动画' : '未跳过动画' }} · {{ r.instruments?.join('、') || '未用仪器' }} ·
        耗材 {{ n(r.instrument_cost)
        }}<span v-if="['profit', 'red'].includes(r.mode)"> · {{ strategyLabel(r.ruleset) }}</span>
      </p>
      <p>
        成交 {{ n(r.sale_price) }} · 仓值 {{ n(r.actual_value) }} · 结算可见红品 {{ n(r.visible_red) }} ·
        全仓红品 {{ n(r.red_total) }} · 实付 {{ n(r.paid) }} · 出售 {{ n(r.sold) }} · 门票
        {{ n(r.ticket) }} · 补充 {{ n(r.refill) }} · 分红 {{ n(r.reward) }}
      </p>
      <p>
        经济净收益 {{ n(r.net_income) }} · 保留藏品估值 {{ n(r.inventory_value)
        }}<span v-if="r.manual_sale"> · 人工核对出售</span><span v-if="r.reconciled"> · 中断后核账</span>
      </p>
      <p v-if="r.closing">
        第 {{ r.closing.round }} 轮按对手实际报价，直接中标至少需
        {{ n(r.closing.minimum) }}。按此价扣除门票和仪器，整仓估算盈亏为
        <b :class="{ loss: r.closing.margin < 0 }">{{ n(r.closing.margin) }}</b
        >。
      </p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>轮次</th>
              <th>可见红 / 金</th>
              <th>游戏估价</th>
              <th>策略参考价</th>
              <th>上限</th>
              <th>计划价</th>
              <th>本方报价</th>
              <th>对手报价或排名</th>
              <th>原因</th>
              <th>上轮对手最高价</th>
              <th>按倍率试算</th>
              <th>本轮仪器</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in r.rounds" :key="t.round_no">
              <td>第 {{ t.round_no }} 轮</td>
              <td>{{ n(t.visible_red) }} / {{ n(t.visible_gold) }}</td>
              <td>{{ n(t.estimate) }}</td>
              <td>{{ n(t.valuation) }}</td>
              <td>{{ n(t.ceiling) }}</td>
              <td>{{ n(t.planned) }}</td>
              <td>{{ n(t.bid) }}{{ t.bid && !t.verified ? '（未核实）' : '' }}</td>
              <td>
                {{
                  t.rank
                    ? '本方第 ' + t.rank + ' 名'
                    : Object.values(t.rivals || {})
                        .map((v) => n(v))
                        .join(' / ') || '—'
                }}
              </td>
              <td>{{ t.reason || '观察' }}</td>
              <td>{{ n(t.rival) }}</td>
              <td>{{ n(t.target) }}</td>
              <td>{{ t.instrument || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  </section>
</template>
<style scoped>
.filter {
  margin: 16px 0 12px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.filter .n-select {
  width: 150px;
}
.empty {
  padding: 36px 8px;
}
.auction-analysis {
  padding: 16px 0;
  min-width: 0;
}
.metrics,
.turns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(176px, 1fr));
  gap: 10px;
}
article {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  padding: 14px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
}
strong {
  font-size: 23px;
  font-weight: 650;
  overflow-wrap: anywhere;
}
small,
p,
span {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.65;
}
.loss {
  color: #d25249;
}
.table-wrap {
  overflow: auto;
}
table {
  border-collapse: collapse;
  width: 100%;
  font-size: 13px;
}
td,
th {
  border-bottom: 1px solid var(--border);
  text-align: right;
  white-space: nowrap;
  padding: 10px;
}
td:nth-child(-n + 2),
th:nth-child(-n + 2) {
  text-align: left;
}
h4 {
  margin: 18px 0 10px;
}
summary {
  cursor: pointer;
  font-size: 13px;
}
progress {
  width: 100%;
  height: 7px;
  accent-color: #18a080;
}
details {
  border-top: 1px solid var(--border);
  padding: 12px 0;
}
</style>
