<script setup lang="ts">
import { ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NPopconfirm, NSelect, NSpin } from 'naive-ui'
import { api, shareId } from './api'
import { auctionModes, redPolicyLabel } from './auction'

type Group = {
  direct_sale_limit?: number | null
  warehouse_clean_at_end?: boolean | null
  ruleset?: string
  red_policy?: string | null
  red_sell_below?: number | null
  warehouse_min_free?: number | null
  warehouse_on_demand?: boolean | null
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
  individual_red_count: number
  individual_red_amount: number
  sold_with_red: number
  kept_red: number
  return_credit: number
  unknown_red_counts: number
  win_cash: number
  positive_wins: number
  cash_payoff: number | null
  red_value: number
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
  timing_ms?: {
    read: number
    intel?: number
    plan_left?: number
    keypad?: number
    tool?: number
    scan?: number
    to_send?: number
    sent_left?: number
    wait?: number
  }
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
  late_verified?: boolean
  confirmation_stalled?: boolean
  input_failure?: string
  frame_rechecks?: number
  withdraw_sent?: boolean
  high_bid_sent?: boolean
  reason?: string
  targets?: string[]
  instrument?: string
  rival?: number
  target?: number
  rivals?: Record<string, number>
}
type Recent = {
  direct_sale_limit?: number | null
  warehouse_clean_at_end?: boolean | null
  ruleset?: string
  red_policy?: string | null
  red_sell_below?: number | null
  warehouse_min_free?: number | null
  warehouse_on_demand?: boolean | null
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
  sale_policy?: string
  red_sold_values?: number[]
  red_checked_values?: number[]
  red_check?: 'protected' | 'high' | 'unverified' | 'low' | null
  red_value?: number
  retained_tier_seven?: string[]
  history_verified?: boolean
  aborted?: boolean
  cash_change: number
  red_acquired: number | null
  red_minimum?: number
  return_credit?: number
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
  warehouse_sales?: { count: number; credit: number; recent: { name: string; price: number; ended: number }[] }
  storage_warning?: { ended: number; credit: number; version: string } | null
  summary: Group
  groups: Group[]
  rounds: {
    round: number
    observed: number
    timing?: {
      sent: number
      unsent: number
      median_ms: number | null
      p95_ms: number | null
      min_left_ms: number | null
    } | null
    red_samples: number
    has_red: number
    visible: number | null
    sent: number
    bids: number
    late_bids?: number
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
  if (ruleset === 'dividend-10k') return '每轮固定出价 10,000'
  if (ruleset === 'pearl-27') return '真珠场小吱稳健争红 27'
  if (ruleset === 'pearl-26') return '真珠场小吱稳健争红 26'
  if (ruleset === 'pearl-25') return '真珠场小吱稳健争红 25'
  if (ruleset === 'pearl-24') return '真珠场小吱稳健争红 24'
  if (ruleset === 'pearl-23') return '真珠场小吱稳健争红 23'
  if (ruleset === 'pearl-22') return '真珠场小吱稳健争红 22'
  if (ruleset === 'pearl-21') return '真珠场红品优先 21'
  if (ruleset === 'pearl-20') return '真珠场盘面估价 20'
  if (ruleset === 'coral-6') return '珊瑚场盘面估价 6'
  if (ruleset === 'pearl-19') return '真珠场小吱稳健争红 19'
  if (ruleset === 'pearl-18') return '真珠场红品优先 18'
  if (ruleset === 'pearl-17') return '真珠场盘面估价 17'
  if (ruleset === 'coral-5') return '珊瑚场盘面估价 5'
  if (ruleset === 'pearl-8') return '真珠场红品 8'
  if (ruleset === 'pearl-7') return '真珠场统一 7'
  if (ruleset === 'coral-4') return '珊瑚场统一 4'
  if (ruleset === 'pearl-6') return '真珠场统一 6'
  if (ruleset === 'pearl-5') return '真珠场统一 5'
  if (ruleset === 'pearl-4') return '真珠场统一 4'
  if (ruleset === 'pearl-3') return '真珠场统一 3'
  if (ruleset === 'coral-3') return '珊瑚场统一 3'
  if (ruleset === 'pearl-2') return '真珠场盈利 2'
  if (ruleset === 'pearl-1') return '真珠场分档 1'
  return ruleset?.replace(/^fixed-(\d+)$/, '固定倍率 $1') || '早期测试'
}
const error = ref('')
const confirming = ref(false)
const refreshed = ref(0)
async function confirmStorage() {
  const warning = data.value?.storage_warning
  if (!warning || confirming.value || shareId) return
  confirming.value = true
  const account = props.account
  try {
    await api('/accounts/' + encodeURIComponent(account) + '/auction-analysis/storage-cleared', 'POST', {
      version: warning.version,
    })
    refreshed.value++
  } catch (e) {
    if (props.account === account) error.value = e instanceof Error ? e.message : '仓位确认失败'
  } finally {
    confirming.value = false
  }
}
const mode = ref('')
const options = [{ label: '全部模式', value: '' }, ...auctionModes]
const states: Record<string, string> = {
  refill: '补全仪器',
  admission: '报名入场',
  instrument_1: '首轮仪器',
  instrument_2: '第二轮仪器',
  won: '中标扣款',
  sale: '出售回款',
  warehouse_sale: '满仓单件出售',
}
const modes: Record<string, string> = Object.fromEntries(auctionModes.map((m) => [m.value, m.label]))
const policy: Record<string, string> = { off: '关闭', stock: '库存', refill: '可补充' }
watch(
  () => [props.account, props.start, props.end, mode.value, props.revision, refreshed.value],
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
function seconds(ms: number | null) {
  return ms == null ? '—' : (ms / 1000).toFixed(1) + ' 秒'
}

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
  <NAlert v-if="data?.storage_warning" type="warning" title="疑似仓库已满，已暂停留红匹配">
    {{ stamp(data.storage_warning.ended) }} 退厅额外回款 {{ n(data.storage_warning.credit) }} 已核账。
    请先手动整理旧仓库与展柜，避免毕业红被自动折现。
    <NPopconfirm
      v-if="!shareId && !data.pending"
      :key="data.storage_warning.version"
      positive-text="确认解除"
      @positive-click="confirmStorage"
    >
      <template #trigger>
        <NButton size="small" :loading="confirming">我已腾出仓位，解除留红暂停</NButton>
      </template>
      已手动腾出仓位？确认后允许后续任务留红，不会操作仓库或立即开局。
    </NPopconfirm>
    <span v-else-if="shareId">请由账号管理者确认仓位。</span>
  </NAlert>
  <NAlert v-if="data?.pending" type="warning"  :title="data.pending.phase === 'warehouse_sale' ? '仓库出售待核账' : '当前账号有一局待核账'">
    {{ stamp(data.pending.created) }} · {{ states[data.pending.phase] || '上次操作' }}
    {{ n(data.pending.amount)
    }}<template v-if="data.pending.bid">
      · 第 {{ data.pending.bid_round }} 轮申请报价 {{ n(data.pending.bid) }}</template
    >。
    金额待核实，暂不计入统计。若任务已中断，请先核对竞拍历史、余额与库存。系统会暂停新匹配，避免重复扣款。
  </NAlert>
  <NAlert v-if="data?.warehouse_sales?.count" type="info" title="仓库出售记录">
    已出售 {{ data.warehouse_sales.count }} 件，回款 {{ n(data.warehouse_sales.credit) }}。仓库回款单列，不计入对局收益。
    <div v-for="sale in data.warehouse_sales.recent" :key="sale.ended">
      {{ stamp(sale.ended) }} · {{ sale.name }} · +{{ n(sale.price) }}
    </div>
  </NAlert>
  <NAlert v-if="error" type="error">{{ error }}</NAlert>
  <NSpin v-else-if="!data" />
  <NEmpty
    v-else-if="!data.summary.matches && !data.summary.unassigned_refill && !data.warehouse_sales?.count"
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
        <small>每小时净入账 · 金贝铢</small
        ><strong :class="{ loss: (data.summary.cash_hour ?? 0) < 0 }">{{
          n(data.summary.cash_hour)
        }}</strong
        ><span>余额合计变化 {{ n(data.summary.cash) }} · 不含藏品估值</span>
      </article>
      <article v-if="data.summary.bidding_matches">
        <small>红品入库</small><strong>{{ data.summary.unknown_red_counts ? '至少 ' : '' }}{{ data.summary.reds }} 件</strong
        ><span>留红估值 {{ n(data.summary.red_value) }} · 每小时 {{ n(data.summary.red_hour) }} 件</span>
      </article>
      <article v-else-if="data.summary.matches">
        <small>平均每局分红</small>
        <strong>{{ n(Math.round(data.summary.reward / data.summary.matches)) }}</strong>
        <span>平均每局耗时 {{ n(data.summary.duration_mean, ' 秒') }}</span>
      </article>
      <article v-if="data.summary.bidding_matches">
        <small>中标局净入账 · 金贝铢</small
        ><strong :class="{ loss: data.summary.win_cash < 0 }">{{ n(data.summary.win_cash) }}</strong
        ><span>中标后余额增加 {{ data.summary.positive_wins }} / {{ data.summary.wins }} 局</span>
      </article>
    </div>
    <p>
      {{ data.summary.matches }} 局 · {{ Math.ceil(data.summary.seconds / 60) }} 分钟 · 门票
      {{ n(data.summary.tickets) }} · 成交实付 {{ n(data.summary.paid) }} · 补全扣款
      {{ n(data.summary.refill) }} · 出售 {{ n(data.summary.sold) }} · 分红 {{ n(data.summary.reward) }}
    </p>
    <p v-if="data.summary.bidding_matches">
      留红 {{ data.summary.kept_red }} 局 · 含红全卖 {{ data.summary.sold_with_red }} 局 · 金贝铢盈亏比 {{ n(data.summary.cash_payoff) }} · 每件红品净成本 {{ n(data.summary.red_cost) }} ·
      仓库留存估值 {{ n(data.summary.inventory) }} · 经济净收益 {{ n(data.summary.net) }}
    </p>
    <p v-if="data.summary.bidding_matches">
      每小时经济净收益 {{ n(data.summary.net_hour) }} · 最差一成平均收益
      {{ n(data.summary.worst_decile) }} · 仪器消耗 {{ n(data.summary.instruments) }} · 未中标且可见红品
      {{ data.summary.missed_red }} 局
    </p>
    <p v-if="data.summary.individual_red_count">
      旧版结算按单价批售红品 {{ n(data.summary.individual_red_count) }} 件，合计 {{ n(data.summary.individual_red_amount) }}，已计入出售。
    </p>
    <p v-if="data.summary.return_credit">
      退厅额外回款 {{ n(data.summary.return_credit) }} 已计入出售。
      <span v-if="data.summary.unknown_red_counts">{{ data.summary.unknown_red_counts }} 局留红件数未核实，暂不计算平均成本和每小时件数。</span>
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
            <th>中标率</th>
            <th>每小时净入账</th>
            <th>中标局净入账</th>
            <th>金贝铢盈亏比</th>
            <th>留红估值</th>
            <th>红品 / 每小时</th>
            <th>有效报价率</th>
            <th>经济净收益</th>
            <th>每小时经济净收益</th>
            <th>经济盈亏比</th>
            <th>对手低于 / 高于仓值成交</th>
            <th>分红</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(g, i) in data.groups" :key="i">
            <td>
              {{ g.venue }} · {{ modes[g.mode] || '旧版竞价' }}
              <small v-if="g.ruleset || g.mode === 'profit' || g.mode === 'red'">{{
                strategyLabel(g.ruleset)
              }}</small>
            </td>
            <td>
              {{ g.assistant || '—' }} · {{ policy[g.tools] }}
              <small v-if="['profit', 'red'].includes(g.mode)">{{ redPolicyLabel(g.red_policy, g.red_sell_below, g.warehouse_min_free, g.warehouse_on_demand, g.direct_sale_limit, g.warehouse_clean_at_end) }}</small>
            </td>
            <td>{{ g.matches }}</td>
            <td>{{ n(g.duration_mean, ' 秒') }}</td>
            <td>
              {{ n(g.win_rate, '%')
              }}<small v-if="g.bidding_matches">{{ g.wins }} / {{ g.bidding_matches }} 局</small>
            </td>
            <td :class="{ loss: (g.cash_hour ?? 0) < 0 }">{{ n(g.cash_hour) }}</td>
            <td :class="{ loss: g.win_cash < 0 }">{{ g.wins ? n(g.win_cash) : '—' }}</td>
            <td>{{ n(g.cash_payoff) }}</td>
            <td>{{ g.bidding_matches ? n(g.red_value) : '—' }}</td>
            <td>{{ g.unknown_red_counts ? '至少 ' : '' }}{{ g.reds }} / {{ n(g.red_hour) }}</td>
            <td>{{ n(g.active_rate, '%') }}</td>
            <td>{{ n(g.net) }}</td>
            <td>{{ n(g.net_hour) }}</td>
            <td>{{ n(g.payoff) }}</td>
            <td>{{ g.bidding_matches ? n(g.below_value) + ' / ' + n(g.above_value) : '—' }}</td>
            <td>
              {{ n(g.reward) }}<span v-if="g.mode === 'dividend'"> · {{ g.zero_reward }} 局为零</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p>
      中标率和有效报价率按竞价模式已核账局数计算，包含放弃局。每小时净入账按余额变化和对局总时长计算，包含门票、补全、实付、出售和分红。中标局净入账只算中标的对局。
    </p>
    <p>
      盈亏比是平均盈利除以平均亏损绝对值，分别按单局金贝铢变化和经济净收益计算。经济净收益包括留存藏品估值，仪器按消耗计价。留红估值计入付费场和海贝场固定出价的中标局，需核实非红藏品出售和红品留仓。缺少数据时显示「—」。
    </p>
    <h4 v-if="data.rounds.length">回合表现</h4>
    <div class="turns">
      <article v-for="r in data.rounds" :key="r.round">
        <b>第 {{ r.round }} 轮</b><span>{{ r.wins }} 中标 / {{ r.bids }} 已核实报价</span>
        <small v-if="r.sent > r.bids">
          另有 {{ r.sent - r.bids }} 次已发送，未核实揭价<template v-if="r.late_bids"
            >，其中 {{ r.late_bids }} 次仅核实进入下一轮</template
          >
        </small>
        <progress
          v-if="r.red_samples"
          :max="r.red_samples"
          :value="r.has_red"
          aria-label="可见红品的对局占比"
        />
        <small>见红 {{ r.has_red }} / {{ r.red_samples }} 局 · 平均 {{ n(r.visible) }} 件</small>
        <small v-if="r.timing?.sent">
          读盘至提交 {{ r.timing.sent }} 次 · 中位 {{ seconds(r.timing.median_ms) }} ·
          P95 {{ seconds(r.timing.p95_ms) }}
        </small>
        <small v-if="r.timing?.sent">提交时最少余约 {{ seconds(r.timing.min_left_ms) }}</small>
        <small v-if="r.timing?.unsent" class="loss">已计划未提交 {{ r.timing.unsent }} 次</small>
      </article>
    </div>
    <h4>最近 {{ data.recent.length }} 局</h4>
    <details v-for="r in data.recent" :key="r.ended">
      <summary>
        {{ stamp(r.ended) }} · {{ r.venue }} · {{ modes[r.mode] || '旧版竞价' }} · {{ r.field }} ·
        {{ r.aborted ? '中途退出' : r.won ? '中标' : '未中标' }}
        <span v-if="r.rounds.some(t => t.withdraw_sent)"> · 已发送放弃</span>
        <span v-else-if="r.rounds.some(t => t.planned && !t.bid)" class="loss"> · 有报价未提交</span>
        · 余额 {{ n(r.cash_change) }} · 入库
        {{ r.red_acquired == null ? (r.red_minimum ? '至少 ' + r.red_minimum + ' 红' : '件数未核实') : (r.return_credit && r.red_acquired ? '推定 ' : '') + r.red_acquired + ' 红' }}
      </summary>
      <p>
        {{ r.lot }} · {{ r.assistant || '未指定帮手' }} · {{ n(r.duration, ' 秒') }} ·
        {{ r.skip_sent ? '已跳过动画' : '未跳过动画' }} · {{ r.instruments?.join('、') || '未用仪器' }} ·
        耗材 {{ n(r.instrument_cost)
        }}<span v-if="r.ruleset === 'dividend-10k'"> · {{ strategyLabel(r.ruleset) }}</span>
        <span v-else-if="['profit', 'red'].includes(r.mode)"> · {{ strategyLabel(r.ruleset) }} · {{ redPolicyLabel(r.red_policy, r.red_sell_below, r.warehouse_min_free, r.warehouse_on_demand, r.direct_sale_limit, r.warehouse_clean_at_end) }}</span>
      </p>
      <p>
        成交 {{ n(r.sale_price) }} · 仓值 {{ n(r.actual_value) }} · 结算可见红品 {{ n(r.visible_red) }} ·
        全仓红品 {{ n(r.red_total) }} · 实付 {{ n(r.paid) }} · 出售 {{ n(r.sold) }} · 门票
        {{ n(r.ticket) }} · 补充 {{ n(r.refill) }} · 分红 {{ n(r.reward) }}
      </p>
      <p>
        经济净收益 {{ n(r.net_income) }} · 保留藏品估值 {{ n(r.inventory_value)
        }}<span v-if="r.manual_sale"> · 人工核对出售</span><span v-if="r.reconciled"> · 中断后核账</span>
        <span v-if="r.sale_policy === 'sell_all'"> · 含红全卖（红品 {{ n(r.red_value) }}）</span>
        <span v-else-if="r.sale_policy === 'mixed_credit'"> · 整仓未批售，退厅折现的品种不明</span>
        <span v-else-if="r.sale_policy === 'unsold'"> · 整仓未出售，非红也已留仓</span>
        <span v-else-if="r.sale_policy === 'keep_red'"> · 仅售非红，留红估值 {{ n(r.inventory_value) }}</span>
        <span v-else-if="r.sale_policy === 'partial_red'"> · 退厅后部分留红</span>
        <span v-else-if="r.sale_policy === 'converted_all'"> · 退厅红品全额折现</span>
        <span v-if="r.red_check === 'high'"> · 有红品达到门槛</span>
        <span v-else-if="r.red_check === 'protected'"> · 毕业目标保护</span>
        <span v-else-if="r.red_check === 'unverified'"> · 未核清所有单价</span>
        <span v-if="r.red_checked_values?.length && !r.red_sold_values?.length"> · 已核单价 {{ r.red_checked_values.map(v => n(v)).join('、') }}</span>
        <span v-if="r.red_sold_values?.length"> · 旧版结算按单价批售 {{ r.red_sold_values.length }} 件红品（{{ r.red_sold_values.map(v => n(v)).join('、') }}）</span>
        <span v-if="r.return_credit"> · 退厅额外回款 {{ n(r.return_credit) }}（已计入出售）</span>
        <span v-if="r.sale_policy === 'no_red'"> · 本局无红品</span>
        <span v-if="r.retained_tier_seven?.length"> · 已留仓 7 档 {{ r.retained_tier_seven.join('、') }}</span>
        <span v-if="r.history_verified"> · 已用竞拍历史核账</span>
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
              <th>对手价推算目标</th>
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
              <td>
                <span v-if="t.withdraw_sent">已发送放弃</span>
                <span v-else-if="t.planned && !t.bid" class="loss">未提交</span>
                <span v-else-if="t.bid && t.late_verified">{{ n(t.bid) }}（仅核实进入下一轮）</span>
                <template v-else>{{ n(t.bid) }}{{ t.bid && !t.verified ? '（未核实）' : '' }}</template>
              </td>
              <td>
                {{
                  t.rank
                    ? '本方第 ' + t.rank + ' 名'
                    : Object.values(t.rivals || {})
                        .map((v) => n(v))
                        .join(' / ') || '—'
                }}
              </td>
              <td>
                {{ t.reason || '观察' }}
                <small v-if="t.input_failure">{{ t.input_failure }}</small>
                <small v-if="t.frame_rechecks">等候新帧 {{ t.frame_rechecks }} 次</small>
                <small v-if="t.high_bid_sent">高价提示金额一致，已再次核对</small>
                <small v-if="t.confirmation_stalled">确认后仍显示键盘，未重复提交</small>
                <small v-if="t.targets?.length">{{ t.targets.join('、') }}</small>
                <small v-if="t.timing_ms?.to_send != null">
                  读盘至提交 {{ seconds(t.timing_ms.to_send) }}
                  <template v-if="t.timing_ms.sent_left != null"> · 余约 {{ seconds(t.timing_ms.sent_left) }}</template>
                </small>
                <small v-if="t.timing_ms">
                  读盘 {{ seconds(t.timing_ms.read) }}
                  <template v-if="t.timing_ms.intel"> · 等情报 {{ seconds(t.timing_ms.intel) }}</template>
                  <template v-if="t.timing_ms.tool"> · 仪器 {{ seconds(t.timing_ms.tool) }}</template>
                  <template v-if="t.timing_ms.scan && t.timing_ms.scan >= 100"> · 滚动 {{ seconds(t.timing_ms.scan) }}</template>
                  <template v-if="t.timing_ms.keypad != null"> · 键盘 {{ seconds(t.timing_ms.keypad) }}</template>
                </small>
              </td>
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
td small {
  display: block;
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
