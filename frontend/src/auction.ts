export const auctionModes = [
  { value: 'observe', label: '仅观察' },
  { value: 'dividend', label: '无本分红' },
  { value: 'profit', label: '盈利优先' },
  { value: 'red', label: '红品优先' },
]
const oldModes: Record<string, string> = { bargain: '首轮捡漏', progressive: '逐轮竞价' }

export const redPolicies = [
  { value: 'protect', label: '保留高价或毕业红（推荐）' },
  { value: 'keep_all', label: '保留全部红品' },
  { value: 'sell_all', label: '全部出售（含红）' },
] as const
export type RedPolicy = (typeof redPolicies)[number]['value']

export function redPolicyLabel(policy?: string | null) {
  return redPolicies.find((p) => p.value === policy)?.label ?? '旧版未记录'
}

export type AuctionSettings = {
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
  red_target?: number | null
  spend_limit?: number | null
}

export function biddingMode(mode?: string) {
  return mode === 'profit' || mode === 'red'
}

export function biddingHelper(settings: AuctionSettings) {
  if (settings.assistant && settings.assistant !== 'auto') return settings.assistant
  return settings.mode === 'red' ? '哈尼娅' : '小吱'
}

export function changeRedPolicy(previous: AuctionSettings, red_policy: RedPolicy): AuctionSettings {
  const next = { ...previous, red_policy }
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
    Object.assign(settings, {
      venue: switching && previous?.venue === '珊瑚场' ? '珊瑚场' : '真珠场',
      assistant: switching ? (previous?.assistant ?? 'auto') : 'auto',
      instruments: (switching && previous?.instruments) || (mode === 'red' ? 'stock' : 'off'),
      spend_limit: switching ? (previous?.spend_limit ?? null) : null,
      // A cash-only sale must be chosen explicitly for the selected mode.
      red_policy: switching && previous?.red_policy === 'keep_all' ? 'keep_all' : 'protect',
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
  if (!settings || !mode || mode === 'observe') return '仅观察 · 不支出'
  const name = oldModes[mode] || auctionModes.find((item) => item.value === mode)?.label
  if (!name) return '仅观察 · 不支出'
  const paid = biddingMode(mode)
  const venue = paid ? (settings.venue ?? '真珠场') : '海贝场'
  const time =
    settings.run_by === 'time'
      ? settings.minutes + ' 分钟'
      : settings.run_by === 'goal'
        ? '按目标停止'
        : '最多 ' + (settings.max_matches ?? 1) + ' 局'
  const parts = [name, venue, time]
  if (paid) parts.push('帮手 ' + biddingHelper(settings))
  if (paid) parts.push(redPolicyLabel(settings.red_policy ?? 'protect'))
  if (settings.red_target) parts.push('获得 ' + settings.red_target + ' 件红品')
  if (settings.balance_floor != null)
    parts.push('余额 ≤ ' + settings.balance_floor.toLocaleString('zh-CN'))
  if (settings.balance_goal) parts.push('余额 ≥ ' + settings.balance_goal.toLocaleString('zh-CN'))
  if (mode === 'dividend') parts.push('不出价')
  else if (settings.spend_limit)
    parts.push('累计上限 ' + settings.spend_limit.toLocaleString('zh-CN') + ' 金贝铢')
  else parts.push(paid ? '按策略出价，未设累计支出上限' : '待设置支出上限')
  if (settings.instruments === 'stock') parts.push('仅用库存鉴定')
  if (settings.instruments === 'refill') parts.push('自动补充仪器')
  return parts.join(' · ')
}
