<script setup lang="ts">
import { computed, watch } from 'vue'
import { NCheckbox, NInputNumber, NRadioButton, NRadioGroup, NSelect } from 'naive-ui'
import {
  allowsWarehouse,
  auctionModes,
  biddingHelper,
  biddingMode,
  changeAuctionMode,
  changeAuctionAssistant,
  changeDividendBid,
  changeRedPolicy,
  defaultSellBelow,
  directSaleLimit,
  dividendBid,
  ordinaryRedLimit,
  redPolicies,
  strategyDefaults,
  xiaozhiRed,
  type AuctionSettings,
} from './auction'

defineProps<{ protection?: string }>()
const config = defineModel<AuctionSettings>({ required: true })
const paid = computed(() => biddingMode(config.value?.mode))
const fixedDividend = computed(() =>
  config.value?.mode === 'dividend' && config.value.dividend_bid === dividendBid,
)
const pearlRed = computed(() => config.value?.mode === 'red' && config.value.venue !== '珊瑚场')
const canScout = computed(() => pearlRed.value && config.value.instruments !== 'off')
watch(canScout, enabled => {
  if (!enabled) delete config.value.red_scout
})
const defaults = computed(() => strategyDefaults(config.value))
const overrides = [
  { key: 'defense_bid', label: '防守参考额' },
  { key: 'heart_bonus', label: '永恒之心加价' },
  { key: 'wave_bonus', label: '碧波天垂加价' },
  { key: 'protect_red_min', label: '结算留红门槛' },
] as const
const fee = computed(() => (config.value?.venue === '珊瑚场' ? 5000 : 20000))
const legacy = computed(() => ['bargain', 'progressive'].includes(config.value?.mode || ''))
const goals = computed(
  () => config.value?.red_target || config.value?.balance_floor != null || config.value?.balance_goal,
)
const venues = [
  { value: '真珠场', label: '真珠场 · 门票 20,000' },
  { value: '珊瑚场', label: '珊瑚场 · 门票 5,000' },
]
const helpers = computed(() => [
  { value: 'auto', label: '自动 · ' + biddingHelper({ mode: config.value.mode }) },
  { value: '小吱', label: '小吱' },
  { value: '哈尼娅', label: '哈尼娅' },
])
const tools = [
  { value: 'off', label: '关闭' },
  { value: 'stock', label: '仅用库存' },
  { value: 'refill', label: '使用并按需补全' },
]
type LimitKey = 'balance_floor' | 'balance_goal' | 'red_target' | 'spend_limit'
const limits: {
  key: LimitKey
  label: string
  initial: number
  min: number
  max?: number
  paid?: boolean
}[] = [
  { key: 'red_target', label: '获得红品达到（件）', initial: 5, min: 1, max: 9999, paid: true },
  { key: 'balance_floor', label: '余额低于或等于', initial: 10000000, min: 0 },
  { key: 'balance_goal', label: '余额高于或等于', initial: 50000000, min: 1 },
  { key: 'spend_limit', label: '累计支出上限', initial: 3000000, min: 1, paid: true },
]
function toggleWarehouse(enabled: boolean) {
  config.value.clean_full_warehouse = enabled
  delete config.value.warehouse_clean_at_start
  delete config.value.warehouse_clean_at_end
  if (fixedDividend.value) {
    config.value.warehouse_clean_at_start = enabled || undefined
    config.value.warehouse_clean_at_end = enabled || undefined
    config.value.red_sell_below = enabled ? ordinaryRedLimit : defaultSellBelow
    return
  }
  if (enabled) {
    config.value.warehouse_on_demand = true
    config.value.warehouse_min_free = 40
  } else {
    delete config.value.warehouse_on_demand
    config.value.warehouse_min_free = 1
    delete config.value.warehouse_nonred_first
    delete config.value.warehouse_clean_every
  }
}

function toggleDemand(enabled: boolean) {
  config.value.warehouse_on_demand = enabled || undefined
  if (enabled) {
    delete config.value.warehouse_clean_every
    delete config.value.warehouse_clean_at_start
    delete config.value.warehouse_clean_at_end
  }
}

function toggleLimit(key: LimitKey, value: number | null) {
  config.value[key] = value
}
</script>
<template>
  <div class="auction-settings">
    <label
      >挂机目标
      <NSelect
        :value="!config?.mode || config.mode === 'observe' ? null : config.mode"
        placeholder="请选择运行模式"
        :options="auctionModes"
        @update:value="(mode) => (config = changeAuctionMode(mode, config))"
      />
    </label>
    <p v-if="!config?.mode || config.mode === 'observe'">旧配置未启用匹配。选择运行模式后才会参与竞拍。</p>
    <template v-else-if="legacy">
      <p>旧版海贝场计划会沿用原有规则。选择新的挂机目标后，可使用新的竞拍策略。</p>
      <label
        >最多局数<NInputNumber v-model:value="config.max_matches" :min="1" :max="10" :precision="0"
      /></label>
      <label
        >累计支出上限<NInputNumber
          v-model:value="config.spend_limit"
          :min="1000"
          :max="999999999"
          :precision="0"
      /></label>
    </template>
    <template v-else>
      <template v-if="pearlRed">
        <label>真珠场竞拍帮手
          <NRadioGroup :value="config.assistant ?? 'auto'" size="small"
            @update:value="value => config = changeAuctionAssistant(config, String(value))">
            <NRadioButton value="auto">自动</NRadioButton>
            <NRadioButton value="小吱">小吱 · 稳健争红</NRadioButton>
            <NRadioButton value="哈尼娅">哈尼娅</NRadioButton>
          </NRadioGroup>
        </label>
        <p v-if="xiaozhiRed(config)">
          首轮优先用超级鉴定仪器看货。发现大货时直接按本方估价争取，普通仓等第三轮揭示后重估。默认按需补全仪器。
        </p>
        <p v-else>自动档使用哈尼娅，开局看 5 件品质和轮廓。多红深仓会提高出价，也可能买贵。</p>
      </template>
      <div class="how-long">
        <NRadioGroup v-model:value="config.run_by" size="small">
          <NRadioButton value="matches">按局数</NRadioButton>
          <NRadioButton value="time">按时长</NRadioButton>
          <NRadioButton value="goal">按目标</NRadioButton>
        </NRadioGroup>
        <NInputNumber
          v-if="config.run_by === 'time'"
          v-model:value="config.minutes"
          :min="1"
          :max="720"
          :precision="0"
        >
          <template #suffix>分钟</template>
        </NInputNumber>
        <NInputNumber
          v-else-if="config.run_by !== 'goal'"
          v-model:value="config.max_matches"
          :min="1"
          :max="999"
          :precision="0"
        >
          <template #suffix>局</template>
        </NInputNumber>
      </div>
      <p v-if="config.run_by === 'time' || config.run_by === 'goal'">
        <template v-if="config.run_by === 'time'">{{ protection }}</template>
        仍受云游戏可用时长限制。任务剩余不足 6 分钟时不再匹配。
      </p>
      <template v-if="config.mode === 'dividend'">
        <NCheckbox
          :checked="fixedDividend"
          @update:checked="on => config = changeDividendBid(config, on)"
        >海贝场每轮固定出价 10,000</NCheckbox>
        <p v-if="fixedDividend">
          海贝场免门票，成交后实际扣款 10,000。未中标可能分红，也可能没有奖励。
          中标后仅在红品合计低于 50 万且未见保护品时随非红品一起出售。
        </p>
        <p v-else>只进免费的海贝场，首轮放弃后等分红。对手盈利时可能没有奖励。</p>
        <NCheckbox v-if="fixedDividend"
          :checked="config.clean_full_warehouse === true"
          @update:checked="toggleWarehouse"
        >开局和收尾逐件出售仓库中 5、4、3 档普通红品（含旧库存）</NCheckbox>
        <p v-if="fixedDividend && config.clean_full_warehouse" class="note">
          保护 7 档大红、锁定品和展柜物品。储钱小哼按 500,001 单独核验。出售无法撤回。
        </p>
      </template>
      <p v-else>
        {{ config.venue || '真珠场' }} · 帮手 {{ biddingHelper(config) }} ·
        {{
          config.instruments === 'refill'
            ? '自动补全仪器'
            : config.instruments === 'stock'
              ? '只用库存仪器'
              : '不用仪器'
        }}。
        {{
          config.mode === 'red' ? '优先竞得红品，余额可能下降' : '以金贝铢净入账为目标，中标仍可能亏损'
        }}。
      </p>
      <NCheckbox :checked="!!config.collect_showcase"
        @update:checked="on => config.collect_showcase = on || undefined"
      >首局前领取展览柜收益</NCheckbox>
      <template v-if="paid">
        <label>中标后如何处理红品
          <NSelect
            :value="config.red_policy ?? 'protect'"
            :options="[...redPolicies]"
            @update:value="(value) => (config = changeRedPolicy(config, value))"
          />
        </label>
        <template v-if="allowsWarehouse(config.red_policy)">
          <p v-if="!config.auto_sell_low_red && config.red_policy === 'sell_loss'">
            仅当成交价高于实际货值、红品合计严格低于 50 万且未见保护品时，随非红品一起卖出。
            如开启仓库清理，还须低于仓库单价门槛。其余情况仅卖非红品。回款会增加现金，不改变本局盈亏。
          </p>
          <p v-else-if="!config.auto_sell_low_red">结算时只卖白至金色藏品，本局红品全部入库。单件出售只在藏品仓库中进行。</p>
          <NCheckbox
            :checked="config.auto_sell_low_red === true"
            @update:checked="on => (config.auto_sell_low_red = on || undefined)"
          >低价普通红品自动整批出售</NCheckbox>
          <p v-if="config.auto_sell_low_red" class="note">
            无论盈亏，仅当本局红品合计严格低于 {{ directSaleLimit(config)?.toLocaleString('zh-CN') }} 金贝铢且完整核实无保护品时，结算整批出售。
            直卖上限为 50 万。混有 7 档大红或识别不全时，保留本局全部红品。
          </p>
          <label v-if="config.auto_sell_low_red || config.clean_full_warehouse">
            {{ config.auto_sell_low_red ? (config.clean_full_warehouse ? '直卖合计与仓库单价门槛' : '直卖红品合计门槛') : '仓库单价门槛' }}
            <NInputNumber
              :value="config.red_sell_below ?? defaultSellBelow"
              :min="1" :max="999999999" :precision="0" :show-button="false"
              @update:value="(value) => (config.red_sell_below = value ?? defaultSellBelow)"
            >
              <template #suffix>金贝铢</template>
            </NInputNumber>
          </label>
          <NCheckbox
            :checked="config.clean_full_warehouse === true"
            @update:checked="toggleWarehouse"
          >允许出售仓库中可售的低价藏品（含旧库存）</NCheckbox>
          <template v-if="config.clean_full_warehouse">
            <NCheckbox
              :checked="config.red_sell_below === ordinaryRedLimit"
              @update:checked="on => config.red_sell_below = on ? ordinaryRedLimit : defaultSellBelow"
            >覆盖 5、4、3 档普通红品（含单价 500,001 的储钱小哼）</NCheckbox>
            <NCheckbox :checked="!!config.warehouse_on_demand" @update:checked="toggleDemand">
              按需清理 · 仓位告警或现金不足才进仓，达标即停
            </NCheckbox>
            <p v-if="config.warehouse_on_demand" class="note">
              收到少于 200 格提示时，腾至 200 格加预留空格。
              {{ config.venue === '珊瑚场' ? '现金低于 120 万时回补到 150 万。' : '现金低于 600 万时先领展览柜收益，仍不足 600 万再逐件出售至 650 万。补资时也会核价非红品。' }}
              不限制出价。若没有可售藏品，留仓内容变化后才再检查。
            </p>
            <NCheckbox
              :checked="config.warehouse_nonred_first === true"
              @update:checked="on => config.warehouse_nonred_first = on || undefined"
            >{{ config.warehouse_on_demand ? '清理时先卖非红，再卖低价红品' : '开局立即清仓，每次先卖非红再卖低价红品（含旧库存）' }}</NCheckbox>
            <NCheckbox v-if="!config.warehouse_on_demand"
              :checked="!!config.warehouse_clean_at_start"
              @update:checked="on => config.warehouse_clean_at_start = on || undefined"
            >开局先清理低价红品（含旧库存）</NCheckbox>
            <NCheckbox v-if="!config.warehouse_on_demand"
              :checked="config.warehouse_clean_every != null"
              @update:checked="(on) => (config.warehouse_clean_every = on ? 20 : null)"
            >定期卖出全部可售低价红品（含旧库存）</NCheckbox>
            <NCheckbox v-if="!config.warehouse_on_demand"
              :checked="config.warehouse_clean_at_end === true"
              @update:checked="on => config.warehouse_clean_at_end = on || undefined"
            >正常结束时再清理一次低价藏品（含旧库存）</NCheckbox>
            <p v-if="config.warehouse_clean_at_end" class="note">
              <template v-if="config.auto_sell_low_red">
                余额低于入场门槛时，清仓到账后会复核预算和时限。条件允许才回原会场续跑。
              </template>
              末局已定期清理、手动取消、出现额外回款或任务剩余不足 6 分钟时跳过收尾清理。
            </p>
            <label v-if="config.warehouse_clean_every != null">清理间隔
              <NInputNumber
                :value="config.warehouse_clean_every"
                :min="1" :max="999" :precision="0"
                @update:value="(value) => (config.warehouse_clean_every = value ?? 20)"
              >
                <template #suffix>局</template>
              </NInputNumber>
            </label>
            <label>预留空格
              <NInputNumber
                :value="config.warehouse_min_free ?? 1"
                :min="1"
                :max="100"
                :precision="0"
                :show-button="false"
                @update:value="(value) => (config.warehouse_min_free = value ?? 1)"
              >
                <template #suffix>格</template>
              </NInputNumber>
            </label>
            <p class="note">
              进仓后先一键整理一次。
              <template v-if="!config.warehouse_on_demand">
                开局及每累计 3 次中标留仓检查一次。仓位不足、收到仓位提示或达到定期间隔时，卖完全部可售品，定期清理包含最后一局。
              </template>
              只卖单价严格低于门槛的普通藏品，包括旧库存。默认仅清理红品。勾选先卖非红后，白至金色也逐件核价。各组先看占格多的，同档原位复核并出售。
              出售无法撤回。保护全部 7 档大红、其他高价值品、锁定品和展柜物品。单件核价不清时跳过。
            </p>
            <p v-if="(config.red_sell_below ?? 0) > 500000">
              单价达到 50 万仍保留，只有名称、单价和 5×5 占格均已核实的储钱小哼可按门槛逐件出售。
            </p>
          </template>
        </template>
        <p v-else-if="config.red_policy === 'sell_all'" class="note">
          红品合计低于 50 万且完整核实无保护品时一起出售。其余情况仅卖非红品。红品入库目标已关闭。
        </p>
        <p v-else>
          本局红品合计达到 {{ Math.min(config.protect_red_min ?? defaults.protect_red_min, 500000).toLocaleString('zh-CN') }} 金贝铢，或发现保护品时，保留全部红品。低于门槛且核实无目标时含红全卖，时间紧或件数不明时保留红品。
        </p>
        <p class="note">
          请预留仓位。退厅时游戏可能自动折现红品。发现额外回款会暂停留红匹配。
        </p>
        <p v-if="config.venue !== '珊瑚场'" class="note">
          真珠场开局前若余额低于 500 万，会先领取可用的展览柜收益。补资后仍不足则停止，不会改打其他会场。
        </p>
      </template>
      <details :open="config.run_by === 'goal' || !!goals || !!config.spend_limit">
        <summary>高级设置与提前停止</summary>
        <p v-if="paid">
          前四轮需超过第二高价的 2、1.6、1.3、1.1 倍，第五轮价高者得。
          只按本方盘面和可用预算出价，确认大货也不跟价。付费场余额下限在下一局匹配前检查。
        </p>
        <p v-if="paid">
          首轮防守参考额含门票与耗材。
          小吱第三轮、哈尼娅前两轮进入决胜。估价达 100 万时提前决胜，按估值分档出价，扣除门票和耗材。
          永恒之心和碧波天垂已标定，仅在图标与估价均核实时加价。
        </p>
        <div v-if="paid" class="option-grid">
          <label>竞拍会场<NSelect v-model:value="config.venue" :options="venues" @update:value="config.defense_bid = null" /></label>
          <label v-if="!pearlRed">竞拍帮手<NSelect v-model:value="config.assistant" :options="helpers" /></label>
          <label>仪器<NSelect v-model:value="config.instruments" :options="tools" /></label>
        </div>
        <template v-if="paid">
          <p v-if="xiaozhiRed(config)">
            按本局估价、红金件数和已读行数判断未揭价值。首两轮核实烟云盏或古旧手提箱时提前按本方估值争取。
            第四、五轮估价停涨时减少未揭部分的预算。
          </p>
          <p v-else-if="pearlRed">
            反复只读到前 16 行且估价偏低时减少加价。核实更多行并见到多件红品时提高竞争力。普通仓不跟随对手出价。
          </p>
          <label>竞拍强度
            <NRadioGroup
              :value="config.bid_aggressiveness ?? 'standard'"
              size="small"
              @update:value="(value) => (config.bid_aggressiveness = value === 'aggressive' ? 'aggressive' : 'standard')"
            >
              <NRadioButton value="standard">标准</NRadioButton>
              <NRadioButton value="aggressive">激进（按上限争取）</NRadioButton>
            </NRadioGroup>
          </label>
          <p v-if="xiaozhiRed(config)">前两轮按盘面从 45 万起算，读到至少 21 行且见红时从 60 万起算。手填防守额会替代自动防守。普通仓决胜时，标准档预留 4% 余量，激进档用足估算预算。</p>
          <p v-else>真珠场第 2–4 轮决胜时，估价达到 100 万，或至少 50 万且可见 3 红及以上，激进档可按本轮上限报价，可能买贵。</p>
          <p>金额单位为金贝铢。留空沿用当前预设，切换付费模式保留手填值，切换会场重置防守参考额。</p>
          <div class="option-grid">
            <label
              v-for="item in overrides.filter(o => o.key !== 'protect_red_min' || (config.red_policy ?? 'protect') === 'protect')"
              :key="item.key"
            >{{ item.label }}
              <NInputNumber
                v-model:value="config[item.key]"
                :placeholder="'默认 ' + defaults[item.key].toLocaleString('zh-CN')"
                :min="item.key === 'defense_bid' ? 1 : 0"
                :max="item.key === 'protect_red_min' ? 500000 : 999999999"
                :precision="0"
                :show-button="false"
                clearable
              />
            </label>
          </div>
        </template>
        <NCheckbox v-if="canScout" :checked="!!config.red_scout"
          @update:checked="value => config.red_scout = value || undefined">
          二轮品鉴 · 确认目标后按上限出价
        </NCheckbox>
        <p v-if="canScout && config.red_scout">
          首轮鉴定和报价已核实，首轮滚动或次轮首屏见红、次轮估价低于百万且时间充足时，再用超级品鉴仪器，额外消耗 10,000。
          确认永恒之心或碧波天垂后按本方预算上限争取，可能买贵。
        </p>
        <p v-if="paid && config.instruments !== 'off'">
          适用于已装备的「超级品鉴仪器组」，首轮按需使用一次超级鉴定仪器。{{
            config.instruments === 'refill'
              ? '缺少所需仪器时会用金贝铢补全整组。'
              : '库存用完后继续无仪器竞拍。'
          }}
        </p>
        <p>任一条件达到后停止匹配。余额以大厅的金贝铢为准，已入场会先完成本局。</p>
        <div
          v-for="limit in limits.filter((item) =>
            (!item.paid || paid || (fixedDividend && item.key === 'spend_limit')) &&
            (item.key !== 'red_target' || config.red_policy !== 'sell_all')
          )"
          :key="limit.key"
          class="limit-row"
        >
          <NCheckbox
            :checked="config[limit.key] != null"
            @update:checked="(enabled) => toggleLimit(limit.key, enabled ? limit.initial : null)"
            >{{ limit.label }}</NCheckbox
          >
          <NInputNumber
            v-if="config[limit.key] != null"
            :value="config[limit.key]"
            :min="limit.key === 'spend_limit' ? (fixedDividend ? dividendBid : fee + 1) : limit.min"
            :max="limit.max || 999999999"
            :precision="0"
            :show-button="false"
            :placeholder="limit.key === 'red_target' ? '件数' : '金贝铢'"
            @update:value="(val) => toggleLimit(limit.key, val)"
          />
        </div>
        <p v-if="paid && config.red_target && config.red_policy !== 'sell_all'">
          未看完整仓时，停止目标只累计双帧确认的红品件数，实际入库可能更多。
        </p>
        <p v-if="config.run_by === 'goal' && !goals" class="note">请至少选择一个可用的停止目标。</p>
        <p v-if="(config.balance_floor ?? 0) >= (config.balance_goal ?? Infinity)" class="note">
          余额上限需要高于下限。
        </p>
        <p v-if="paid && config.spend_limit != null && config.spend_limit <= fee" class="note">
          累计支出上限要高于当前门票。
        </p>
      </details>
      <p class="risk">
        <template v-if="paid"
          >每局门票 {{ fee.toLocaleString('zh-CN') }} 金贝铢，{{
            config.spend_limit == null
              ? '未设累计支出上限'
              : '本次累计支出上限 ' + config.spend_limit.toLocaleString('zh-CN')
          }}。门票、中标和补全都会实际扣款，竞拍可能亏损。</template
        >自动挂机有账号处罚风险。
      </p>
    </template>
  </div>
</template>
<style scoped>
.auction-settings {
  display: grid;
  gap: 12px;
  min-width: 0;
}
label {
  display: grid;
  gap: 6px;
  min-width: 0;
}
p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.65;
}
.how-long,
.limit-row {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: space-between;
  flex-wrap: wrap;
}
.how-long .n-input-number,
.limit-row .n-input-number {
  min-width: 112px;
  max-width: 154px;
  flex: 1;
}
details {
  border-top: 1px solid var(--border);
  padding-top: 10px;
}
summary {
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
}
details[open] > :not(summary) {
  margin-top: 10px;
}
.option-grid {
  display: grid;
  gap: 10px;
  grid-template-columns: repeat(auto-fit, minmax(158px, 1fr));
}
.note {
  color: var(--warning, #b57519);
}
.risk {
  font-size: 12px;
}
</style>
