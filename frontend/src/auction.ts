export const auctionModes = [
  { value: 'dividend', label: '无本分红' },
  { value: 'profit', label: '盈利优先' },
  { value: 'red', label: '红品优先' },
]
const oldModes: Record<string, string> = { bargain: '首轮捡漏', progressive: '逐轮竞价' }

export const defaultSellBelow = 400_000
export const ordinaryRedLimit = 500_002
export const dividendBid = 10_000
export const redPolicies = [
  { value: 'keep_all', label: '本局保留全部红品（推荐）' },
  { value: 'sell_loss', label: '买贵时卖普通红品' },
  { value: 'protect', label: '按红品合计保留高价或毕业红' },
  { value: 'sell_all', label: '出售普通藏品（保留大红）' },
] as const
export type RedPolicy = (typeof redPolicies)[number]['value']

export function allowsWarehouse(policy?: string | null) {
  return policy === 'keep_all' || policy === 'sell_loss'
}

export function redPolicyLabel(policy?: string | null, threshold?: number | null, reserve?: number | null, onDemand?: boolean | null, directLimit?: number | null, atEnd?: boolean | null) {
  if (policy === 'by_item')
    return '旧版结算逐件核价（' + (threshold ?? defaultSellBelow).toLocaleString('zh-CN') + '）'
  const title = directLimit != null && allowsWarehouse(policy)
    ? `低价普通红品自动整批出售（红品合计低于 ${directLimit.toLocaleString('zh-CN')}）`
    : policy === 'sell_loss'
    ? '买贵时卖普通红品（红品合计低于 ' + Math.min(threshold ?? 500000, 500000).toLocaleString('zh-CN') + '）'
    : '本局保留全部红品'
  if ((policy === 'sell_loss' || directLimit != null) && !threshold) return title
  if (allowsWarehouse(policy) && threshold) {
    const limit = threshold.toLocaleString('zh-CN')
    const suffix = atEnd ? ' · 收尾时清理低价库存' : ''
    if (onDemand) return `${title} · 仓位告警或现金不足才卖，单价低于 ${limit}，达标即停`
    if (reserve && reserve > 1)
      return `${title} · 空位少于 ${reserve} 格时或收到仓位提示后，从大到小售出全部单价低于 ${limit} 的可售红品（含旧库存）${suffix}`
    return `${title} · 满仓时或收到仓位提示后，从大到小售出全部单价低于 ${limit} 的可售红品（含旧库存）${suffix}`
  }
  return redPolicies.find((p) => p.value === policy)?.label ?? '旧版未记录'
}

export type AuctionSettings = {
  dividend_bid?: number | null
  collect_showcase?: boolean | null
  red_scout?: boolean | null
  defense_bid?: number | null
  heart_bonus?: number | null
  wave_bonus?: number | null
  protect_red_min?: number | null
  bid_aggressiveness?: 'standard' | 'aggressive' | null
  mode?: string
  run_by?: 'matches' | 'time' | 'goal'
  minutes?: number
  max_matches?: number
  venue?: string | null
  assistant?: string
  instruments?: 'off' | 'stock' | 'refill'
  balance_floor?: number | null
  balance_goal?: number | null
  red_policy?: RedPolicy
  red_sell_below?: number
  auto_sell_low_red?: boolean
  clean_full_warehouse?: boolean
  warehouse_clean_at_start?: boolean | null
  warehouse_on_demand?: boolean | null
  warehouse_nonred_first?: boolean | null
  warehouse_clean_every?: number | null
  warehouse_clean_at_end?: boolean | null
  warehouse_min_free?: number
  red_target?: number | null
  spend_limit?: number | null
}

export function directSaleLimit(settings: AuctionSettings) {
  if (!settings.auto_sell_low_red || !allowsWarehouse(settings.red_policy)) return null
  return Math.min(settings.red_sell_below ?? defaultSellBelow, settings.protect_red_min ?? 500000, 500000)
}

export function strategyDefaults(settings: AuctionSettings) {
  const red = settings.mode === 'red'
  return {
    defense_bid: settings.venue === '珊瑚场' ? (red ? 220000 : 180000) : (red && !xiaozhiRed(settings) ? 600000 : 450000),
    heart_bonus: red ? 250000 : 150000,
    wave_bonus: red ? 990000 : 600000,
    protect_red_min: 500000,
  }
}

// Only newly added modules may start in a live mode. An old, inactive
// configuration must never start matching merely because it was opened.
export function newAuctionSettings(previous?: AuctionSettings): AuctionSettings {
  return !previous?.mode || previous.mode === 'observe'
    ? changeAuctionMode('dividend')
    : { ...previous }
}

export function biddingMode(mode?: string) {
  return mode === 'profit' || mode === 'red'
}

export function changeDividendBid(previous: AuctionSettings, enabled: boolean): AuctionSettings {
  if (previous.mode !== 'dividend') return previous
  if (enabled) return { ...previous, dividend_bid: dividendBid, spend_limit: null }
  // Do not leave a hidden inventory permission after switching back to zero spend.
  return { ...changeAuctionMode('dividend', previous), collect_showcase: previous.collect_showcase }
}

export function biddingHelper(settings: AuctionSettings) {
  if (settings.assistant && settings.assistant !== 'auto') return settings.assistant
  return settings.mode === 'red' ? '哈尼娅' : '小吱'
}

export function changeAuctionAssistant(previous: AuctionSettings, assistant: string): AuctionSettings {
  const next = { ...previous, assistant }
  // Xiaozhi's red strategy is item-first. A newly selected Xiaozhi strategy
  // must not keep the red-mode stock-only default that belongs to Haniya.
  if (
    previous.mode === 'red' &&
    previous.venue !== '珊瑚场' &&
    assistant === '小吱' &&
    previous.instruments === 'stock'
  )
    next.instruments = 'refill'
  return next
}

export function xiaozhiRed(settings: AuctionSettings) {
  return settings.mode === 'red' && settings.venue !== '珊瑚场' && biddingHelper(settings) === '小吱'
}

export function changeRedPolicy(previous: AuctionSettings, red_policy: RedPolicy): AuctionSettings {
  const next = { ...previous, red_policy }
  if (red_policy !== 'protect') delete next.protect_red_min
  if (allowsWarehouse(red_policy)) next.red_sell_below ??= defaultSellBelow
  else {
    delete next.auto_sell_low_red
    delete next.clean_full_warehouse
    delete next.warehouse_on_demand
    delete next.warehouse_nonred_first
    delete next.warehouse_min_free
    delete next.warehouse_clean_every
    delete next.warehouse_clean_at_start
    delete next.warehouse_clean_at_end
  }
  if (red_policy === 'sell_all') {
    next.red_target = null
    if (next.run_by === 'goal' && !next.balance_goal && next.balance_floor == null)
      next.run_by = 'matches'
  }
  return next
}

export function changeAuctionMode(mode: string, previous?: AuctionSettings): AuctionSettings {
  const max_matches = Math.min(
    previous?.max_matches ?? 1,
    mode === 'observe' || oldModes[mode] ? 10 : 999,
  )
  if (oldModes[mode] || mode === 'observe')
    return { mode, max_matches, spend_limit: mode === 'observe' ? 0 : null }
  const paid = biddingMode(mode)
  const settings: AuctionSettings = {
    mode,
    max_matches,
    minutes: previous?.minutes ?? 30,
    run_by: previous?.run_by || 'matches',
    balance_floor: previous?.balance_floor,
    balance_goal: previous?.balance_goal,
    spend_limit: 0,
  }
  if (paid) {
    const switching = biddingMode(previous?.mode)
    const warehouse = switching && allowsWarehouse(previous?.red_policy) && previous?.clean_full_warehouse === true
    if (switching && previous) {
      settings.defense_bid = previous.defense_bid
      settings.heart_bonus = previous.heart_bonus
      settings.wave_bonus = previous.wave_bonus
      settings.bid_aggressiveness = previous.bid_aggressiveness
      if ((previous.red_policy ?? 'protect') === 'protect')
        settings.protect_red_min = previous.protect_red_min
    }
    Object.assign(settings, {
      venue: switching && previous?.venue === '珊瑚场' ? '珊瑚场' : '真珠场',
      assistant: switching ? (previous?.assistant ?? 'auto') : 'auto',
      instruments: (switching && previous?.instruments) || (mode === 'red' ? 'stock' : 'off'),
      spend_limit: switching ? (previous?.spend_limit ?? null) : null,
      // A cash-only sale must be chosen explicitly for the selected mode.
      red_policy: !switching
        ? 'keep_all'
        : previous?.red_policy === 'sell_all'
          ? 'protect'
          : previous?.red_policy ?? 'protect',
      red_sell_below: (switching && previous?.red_sell_below) || defaultSellBelow,
      auto_sell_low_red: switching && allowsWarehouse(previous?.red_policy) ? previous?.auto_sell_low_red : undefined,
      clean_full_warehouse: warehouse,
      warehouse_on_demand: warehouse ? previous.warehouse_on_demand : undefined,
      warehouse_nonred_first: warehouse ? previous.warehouse_nonred_first : undefined,
      warehouse_clean_every: warehouse ? previous.warehouse_clean_every : undefined,
      warehouse_clean_at_start: warehouse && !previous.warehouse_on_demand ? previous.warehouse_clean_at_start : undefined,
      warehouse_clean_at_end: warehouse && !previous.warehouse_on_demand ? previous.warehouse_clean_at_end : undefined,
      warehouse_min_free: warehouse ? previous.warehouse_min_free ?? 1 : 1,
      red_target: switching ? previous?.red_target : null,
    })
  }
  if (
    settings.run_by === 'goal' &&
    !settings.red_target &&
    !settings.balance_goal &&
    settings.balance_floor == null
  )
    settings.run_by = 'matches'
  return settings
}

export function auctionSummary(settings?: AuctionSettings) {
  const mode = settings?.mode
  if (!settings || !mode || mode === 'observe') return '未启用匹配 · 不支出'
  const name = oldModes[mode] || auctionModes.find((item) => item.value === mode)?.label
  if (!name) return '未启用匹配 · 不支出'
  const paid = biddingMode(mode)
  const venue = paid ? (settings.venue ?? '真珠场') : '海贝场'
  const time =
    settings.run_by === 'time'
      ? settings.minutes + ' 分钟'
      : settings.run_by === 'goal'
        ? '按目标停止'
        : '最多 ' + (settings.max_matches ?? 1) + ' 局'
  const parts = [name, venue, time]
  if (settings.collect_showcase) parts.push('开局领取展柜收益')
  if (paid) parts.push('帮手 ' + biddingHelper(settings) + (xiaozhiRed(settings) ? ' · 稳健争红' : ''))
  if (paid) {
    const threshold = settings.clean_full_warehouse ? settings.red_sell_below ?? defaultSellBelow : null
    if (settings.bid_aggressiveness === 'aggressive') parts.push('激进防守')
    if (settings.defense_bid != null) parts.push('防守参考 ' + settings.defense_bid.toLocaleString('zh-CN'))
    if ((settings.red_policy ?? 'protect') === 'protect' && settings.protect_red_min != null)
      parts.push('留红门槛 ' + Math.min(settings.protect_red_min, 500000).toLocaleString('zh-CN'))
    parts.push(redPolicyLabel(settings.red_policy ?? 'protect', threshold, settings.warehouse_min_free, settings.warehouse_on_demand, directSaleLimit(settings), settings.warehouse_clean_at_end))
  }
  if (paid && settings.clean_full_warehouse && settings.warehouse_nonred_first)
    parts.push(settings.warehouse_on_demand ? '按需清理，先非红后低价红品' : '开局即清仓，先非红后低价红品')
  if (paid && settings.clean_full_warehouse && settings.warehouse_clean_every)
    parts.push(`每 ${settings.warehouse_clean_every} 局清理全部低价红品`)
  if (settings.clean_full_warehouse && settings.warehouse_clean_at_start)
    parts.push('开局逐件出售低价红品（含旧库存）')
  if (settings.red_target) parts.push('获得 ' + settings.red_target + ' 件红品')
  if (settings.balance_floor != null)
    parts.push('余额 ≤ ' + settings.balance_floor.toLocaleString('zh-CN'))
  if (settings.balance_goal) parts.push('余额 ≥ ' + settings.balance_goal.toLocaleString('zh-CN'))
  if (mode === 'dividend') {
    if (settings.dividend_bid === dividendBid) {
      parts.push('每轮固定出价 10,000，成交扣款')
      if (settings.warehouse_clean_at_end) parts.push('收尾清理低价红品')
      if (settings.spend_limit) parts.push('累计上限 ' + settings.spend_limit.toLocaleString('zh-CN'))
    } else parts.push('不出价')
  }
  else if (settings.spend_limit)
    parts.push('累计上限 ' + settings.spend_limit.toLocaleString('zh-CN') + ' 金贝铢')
  else parts.push(paid ? '按策略出价，未设累计支出上限' : '待设置支出上限')
  if (settings.instruments === 'stock') parts.push('仅用库存仪器')
  if (settings.red_scout) parts.push('二轮品鉴 · 确认目标后按上限出价')
  if (settings.instruments === 'refill') parts.push('自动补充仪器')
  return parts.join(' · ')
}
