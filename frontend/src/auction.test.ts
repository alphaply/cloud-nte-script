import { describe, expect, it } from 'vitest'
import { auctionSummary, biddingHelper, changeAuctionMode, changeRedPolicy, redPolicyLabel } from './auction'

describe('即刻落槌模式', () => {
  it('摘要显示自动选择的实际帮手，并保留手动指定的角色', () => {
    const profit = changeAuctionMode('profit')
    expect(biddingHelper(profit)).toBe('小吱')
    expect(auctionSummary(profit)).toContain('帮手 小吱')
    const red = changeAuctionMode('red', profit)
    expect(auctionSummary(red)).toContain('帮手 哈尼娅')
    const custom = { ...profit, assistant: '哈尼娅' }
    expect(biddingHelper(custom)).toBe('哈尼娅')
    expect(auctionSummary(custom)).toContain('帮手 哈尼娅')
    expect(auctionSummary(changeAuctionMode('dividend', custom))).not.toContain('帮手')
  })

  it('在付费模式之间保留明确选择，回到海贝场时清除所有付费项', () => {
    const paid = changeAuctionMode('profit', {
      mode: 'red',
      venue: '珊瑚场',
      run_by: 'goal',
      red_target: 5,
      assistant: '小吱',
      instruments: 'refill',
      spend_limit: 900000,
    })
    expect(paid).toMatchObject({
      mode: 'profit',
      venue: '珊瑚场',
      red_target: 5,
      red_policy: 'protect',
      run_by: 'goal',
      assistant: '小吱',
      instruments: 'refill',
      spend_limit: 900000,
    })
    expect(auctionSummary(paid)).toContain('保留高价或毕业红')
    const free = changeAuctionMode('dividend', paid)
    expect(free).toMatchObject({ mode: 'dividend', run_by: 'matches', spend_limit: 0 })
    for (const field of ['venue', 'assistant', 'instruments', 'red_target', 'red_policy'])
      expect(free).not.toHaveProperty(field)
    expect(auctionSummary(free)).not.toContain('补充')
  })
  it.each(['profit', 'red'])('%s 默认保护毕业红，明确全卖才清除红品目标', (mode) => {
    const selected = changeAuctionMode(mode)
    expect(selected.red_policy).toBe('protect')
    expect(auctionSummary({ mode })).toContain('保留高价或毕业红')
    expect(redPolicyLabel(null)).toBe('旧版未记录')
    const keep = changeRedPolicy({ ...selected, run_by: 'goal', red_target: 3 }, 'keep_all')
    expect(auctionSummary(keep)).toContain('保留全部红品')
    expect(keep.red_target).toBe(3)
    expect(changeRedPolicy(keep, 'protect').red_target).toBe(3)
    const sell = changeRedPolicy(keep, 'sell_all')
    expect(sell.red_target).toBeNull()
    expect(sell.run_by).toBe('matches')
    expect(auctionSummary(sell)).toContain('全部出售（含红）')
    expect(changeRedPolicy({ ...keep, balance_floor: 0 }, 'sell_all').run_by).toBe('goal')
    expect(changeAuctionMode(mode === 'red' ? 'profit' : 'red', sell).red_policy).toBe('protect')
  })

  it('首次切换到红品模式会显示金额风险并沿用停止时间', () => {
    const paid = changeAuctionMode('red', {
      mode: 'dividend',
      run_by: 'time',
      minutes: 60,
      balance_goal: 50000000,
    })
    expect(paid).toMatchObject({
      venue: '真珠场',
      assistant: 'auto',
      instruments: 'stock',
      spend_limit: null,
    })
    expect(auctionSummary(paid)).toContain('红品优先 · 真珠场 · 60 分钟')
    expect(auctionSummary(paid)).toContain('未设累计支出上限')
    expect(auctionSummary(paid)).toContain('余额 ≥ 50,000,000')
  })
  it('旧预算不启用报价，切换到竞价时必须重新填金额', () => {
    expect(auctionSummary({ spend_limit: 50000 })).toBe('仅观察 · 不支出')
    const previous = { mode: 'observe', max_matches: 3, spend_limit: 50000 }
    const next = changeAuctionMode('bargain', previous)
    expect(next).toEqual({ mode: 'bargain', max_matches: 3, spend_limit: null })
    expect(auctionSummary(next)).toContain('待设置支出上限')
    expect(auctionSummary({ ...next, spend_limit: 10000 })).toBe(
      '首轮捡漏 · 海贝场 · 最多 3 局 · 累计上限 10,000 金贝铢',
    )
  })
  it('免费模式清空金额，计划摘要显示局数和实际操作', () => {
    const config = changeAuctionMode('dividend', { max_matches: 2 })
    expect(config.spend_limit).toBe(0)
    expect(auctionSummary(config)).toBe('无本分红 · 海贝场 · 最多 2 局 · 不出价')
    expect(auctionSummary({ mode: 'progressive', spend_limit: 1000 })).toContain('逐轮竞价')
  })
})
