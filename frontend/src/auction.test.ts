import { describe, expect, it } from 'vitest'
import { auctionModes, newAuctionSettings, auctionSummary, biddingHelper, changeAuctionAssistant, changeAuctionMode, changeDividendBid, changeRedPolicy, ordinaryRedLimit, redPolicyLabel, strategyDefaults, xiaozhiRed } from './auction'

describe('即刻落槌模式', () => {
  it('海贝场需显式选择一万，撤销时收回库存权限并保留单独选择的展柜收益', () => {
    const free = newAuctionSettings()
    expect(free.dividend_bid).toBeUndefined()
    expect(auctionSummary(free)).toContain('不出价')
    const bid = changeDividendBid(free, true)
    expect(bid).toMatchObject({ mode: 'dividend', dividend_bid: 10_000, spend_limit: null })
    expect(auctionSummary(bid)).toContain('每轮固定出价 10,000，成交扣款')
    const selected = {
      ...bid, collect_showcase: true, clean_full_warehouse: true, red_sell_below: ordinaryRedLimit,
      warehouse_clean_at_start: true, warehouse_clean_at_end: true, spend_limit: 20_000,
    }
    const summary = auctionSummary(selected)
    for (const text of ['开局领取展柜收益', '含旧库存', '收尾清理', '累计上限 20,000'])
      expect(summary).toContain(text)
    const off = changeDividendBid(selected, false)
    expect(off).toMatchObject({ mode: 'dividend', spend_limit: 0, collect_showcase: true })
    for (const key of ['dividend_bid', 'clean_full_warehouse', 'warehouse_clean_at_start', 'warehouse_clean_at_end'])
      expect(off).not.toHaveProperty(key)
    const paid = changeAuctionMode('red', selected)
    expect(paid.dividend_bid).toBeUndefined()
    expect(paid.clean_full_warehouse).toBeFalsy()
    expect(changeDividendBid(paid, true)).toBe(paid)
  })

  it('开局逐件清理只在已授权的非按需计划间保留，整批直卖仍限制为五十万以下', () => {
    const plan = {
      ...changeAuctionMode('red'), clean_full_warehouse: true, warehouse_clean_at_start: true,
      auto_sell_low_red: true, red_sell_below: ordinaryRedLimit,
    }
    expect(ordinaryRedLimit).toBe(500_002)
    expect(auctionSummary(plan)).toContain('红品合计低于 500,000')
    expect(auctionSummary(plan)).toContain('单价低于 500,002')
    expect(changeAuctionMode('profit', plan).warehouse_clean_at_start).toBe(true)
    expect(changeAuctionMode('profit', { ...plan, warehouse_on_demand: true }).warehouse_clean_at_start).toBeUndefined()
    expect(changeRedPolicy(plan, 'protect').warehouse_clean_at_start).toBeUndefined()
    expect(auctionSummary({ mode: 'red', red_policy: 'protect', protect_red_min: 1_000_000 }))
      .toContain('留红门槛 500,000')
  })

  it('真珠场可指定小吱稳健争红，保留原自动帮手和仪器授权', () => {
    const original = changeAuctionMode('red')
    expect(biddingHelper(original)).toBe('哈尼娅')
    const red = { ...original, assistant: '小吱' }
    expect(xiaozhiRed(red)).toBe(true)
    expect(strategyDefaults(red).defense_bid).toBe(450000)
    expect(strategyDefaults(original).defense_bid).toBe(600000)
    expect(strategyDefaults({ ...red, venue: '珊瑚场' }).defense_bid).toBe(220000)
    expect(auctionSummary(red)).toContain('小吱 · 稳健争红')
    expect(auctionSummary(red)).not.toContain('二轮品鉴')
    expect(auctionSummary(red)).not.toContain('自动补充')
    expect(xiaozhiRed({ ...red, venue: '珊瑚场' })).toBe(false)
    const profit = changeAuctionMode('profit', { ...red, red_scout: true })
    expect(xiaozhiRed(profit)).toBe(false)
    expect(profit.red_scout).toBeUndefined()
  })

  it('选择小吱红品策略时把红品默认仪器切到补全', () => {
    const red = changeAuctionMode('red')
    expect(red.instruments).toBe('stock')
    const xiaozhi = changeAuctionAssistant(red, '小吱')
    expect(xiaozhi.instruments).toBe('refill')
    expect(changeAuctionAssistant({ ...xiaozhi, instruments: 'refill' }, '哈尼娅').instruments).toBe('refill')
    expect(changeAuctionAssistant({ ...red, instruments: 'off' }, '小吱').instruments).toBe('off')
  })
  it('买贵时卖普通红品保留仓库设置，结算门槛取更低一项', () => {
    const on = { ...changeAuctionMode('red'), clean_full_warehouse: true, red_sell_below: 700000, warehouse_on_demand: true }
    const next = changeRedPolicy(on, 'sell_loss')
    expect(next.warehouse_on_demand).toBe(true)
    expect(auctionSummary(next)).toContain('买贵时卖普通红品（红品合计低于 500,000）')
    expect(auctionSummary(next)).toContain('仓位告警或现金不足才卖')
    expect(redPolicyLabel('sell_loss', 320000)).toContain('合计低于 320,000')
    expect(changeAuctionMode('profit', next).warehouse_on_demand).toBe(true)
    expect(changeRedPolicy(next, 'protect').warehouse_on_demand).toBeUndefined()
  })

  it('低价普通红品自动整批出售开关会随付费模式保留', () => {
    const red = { ...changeAuctionMode('red'), auto_sell_low_red: true }
    expect(auctionSummary(red)).toContain('低价普通红品自动整批出售')
    expect(auctionSummary(red)).toContain('红品合计低于 400,000')
    expect(auctionSummary(red)).not.toContain('保留全部红品')
    expect(auctionSummary({ ...red, red_sell_below: 900000 })).toContain('红品合计低于 500,000')
    expect(changeRedPolicy(red, 'protect').auto_sell_low_red).toBeUndefined()
    expect(changeAuctionMode('profit', red).auto_sell_low_red).toBe(true)
    expect(changeAuctionMode('dividend', red).auto_sell_low_red).toBeUndefined()
  })

  it('收尾清理只保留在已明确授权且关闭按需清理的留红配置中', () => {
    const opt = { ...changeAuctionMode('red'), clean_full_warehouse: true, warehouse_clean_at_end: true }
    expect(auctionSummary(opt)).toContain('收尾时清理低价库存')
    expect(changeAuctionMode('profit', opt).warehouse_clean_at_end).toBe(true)
    expect(changeAuctionMode('profit', { ...opt, warehouse_on_demand: true }).warehouse_clean_at_end).toBeUndefined()
    expect(changeRedPolicy(opt, 'protect').warehouse_clean_at_end).toBeUndefined()
  })

  it('按需清理保留在付费留红模式，摘要正确区分开局清仓', () => {
    const on = { ...changeAuctionMode('red'), clean_full_warehouse: true, warehouse_on_demand: true, warehouse_nonred_first: true }
    expect(auctionSummary(on)).toContain('仓位告警或现金不足才卖')
    expect(auctionSummary(on)).not.toContain('开局即清仓')
    expect(changeAuctionMode('profit', on).warehouse_on_demand).toBe(true)
    expect(changeRedPolicy(on, 'protect').warehouse_on_demand).toBeUndefined()
    expect(changeAuctionMode('dividend', on).warehouse_on_demand).toBeUndefined()
  })

  it('旧清仓设置不扩大出售范围，开局清仓依赖付费留红模式', () => {
    const old = { ...changeAuctionMode('red'), clean_full_warehouse: true }
    expect(auctionSummary(old)).not.toContain('开局即清仓')
    const preset = { ...old, warehouse_nonred_first: true }
    expect(auctionSummary(preset)).toContain('先非红后低价红品')
    expect(changeAuctionMode('profit', preset).warehouse_nonred_first).toBe(true)
    expect(changeRedPolicy(preset, 'protect').warehouse_nonred_first).toBeUndefined()
    expect(changeAuctionMode('dividend', preset).warehouse_nonred_first).toBeUndefined()
  })

  it('二轮品鉴须主动启用且不带入盈利模式', () => {
    const red = changeAuctionMode('red')
    expect(red.red_scout).toBeUndefined()
    red.red_scout = true
    expect(auctionSummary(red)).toContain('二轮品鉴')
    expect(changeAuctionMode('profit', red).red_scout).toBeUndefined()
  })

  it('清理间隔仅在启用仓库清理的付费留红模式间保留', () => {
    const preset = { ...changeAuctionMode('red'), clean_full_warehouse: true, warehouse_clean_every: 20 }
    expect(auctionSummary(preset)).toContain('每 20 局清理全部低价红品')
    expect(changeAuctionMode('profit', preset).warehouse_clean_every).toBe(20)
    expect(changeAuctionMode('dividend', preset).warehouse_clean_every).toBeUndefined()
    expect(changeRedPolicy(preset, 'protect').warehouse_clean_every).toBeUndefined()
    expect(changeAuctionMode('profit', { ...preset, clean_full_warehouse: false }).warehouse_clean_every).toBeUndefined()
  })

  it('新增默认免费分红，已有未启用配置不会被打开或保存操作自动启用', () => {
    expect(auctionModes.map(m => m.value)).toEqual(['dividend', 'profit', 'red'])
    const legacy = { mode: 'observe', spend_limit: 7500000 }
    expect(newAuctionSettings()).toMatchObject({ mode: 'dividend', spend_limit: 0, max_matches: 1 })
    expect(newAuctionSettings(legacy)).toMatchObject({ mode: 'dividend', spend_limit: 0 })
    expect(auctionSummary(legacy)).toContain('未启用匹配')
    expect(newAuctionSettings({ mode: 'profit', red_target: 4 })).toEqual({ mode: 'profit', red_target: 4 })
  })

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
  it.each(['profit', 'red'])('%s 新建时默认留红，选择出售普通藏品才清除红品目标', (mode) => {
    const selected = changeAuctionMode(mode)
    expect(selected.red_policy).toBe('keep_all')
    expect(selected.red_sell_below).toBe(400000)
    expect(auctionSummary(selected)).toContain('本局保留全部红品')
    expect(auctionSummary(selected)).not.toContain('400,000')
    expect(redPolicyLabel('by_item', 400000)).toBe('旧版结算逐件核价（400,000）')
    const custom = changeAuctionMode(mode === 'red' ? 'profit' : 'red', { ...selected, red_sell_below: 320000, clean_full_warehouse: true })
    expect(auctionSummary(custom)).toContain('满仓时或收到仓位提示后，从大到小售出全部单价低于 320,000 的可售红品')
    expect(changeRedPolicy({mode, red_target: 5}, 'keep_all')).toMatchObject({red_sell_below: 400000, red_target: 5})
    expect(auctionSummary({ mode })).toContain('保留高价或毕业红')
    expect(redPolicyLabel(null)).toBe('旧版未记录')
    const keep = changeRedPolicy({ ...selected, run_by: 'goal', red_target: 3 }, 'keep_all')
    expect(auctionSummary(keep)).toContain('保留全部红品')
    expect(keep.red_target).toBe(3)
    expect(changeRedPolicy(keep, 'protect').red_target).toBe(3)
    const sell = changeRedPolicy(keep, 'sell_all')
    expect(sell.red_target).toBeNull()
    expect(sell.run_by).toBe('matches')
    expect(auctionSummary(sell)).toContain('出售普通藏品（保留大红）')
    expect(changeRedPolicy({ ...keep, balance_floor: 0 }, 'sell_all').run_by).toBe('goal')
    expect(changeAuctionMode(mode === 'red' ? 'profit' : 'red', sell).red_policy).toBe('protect')
  })

  it('预留空格只在启用单件清理时生效并在切换策略时清除', () => {
    const preset = { ...changeAuctionMode('red'), clean_full_warehouse: true, warehouse_min_free: 30 }
    expect(auctionSummary(preset)).toContain('空位少于 30 格')
    expect(changeAuctionMode('profit', preset).warehouse_min_free).toBe(30)
    expect(changeRedPolicy(preset, 'protect').warehouse_min_free).toBeUndefined()
    expect(changeAuctionMode('profit', { ...preset, clean_full_warehouse: false }).warehouse_min_free).toBe(1)
    expect(auctionSummary({ ...preset, warehouse_min_free: 1 })).toContain('满仓时')
  })

  it('清理满仓需要单独启用，退出本局留红档或付费模式后清除', () => {
    const initial = changeAuctionMode('red')
    expect(initial.clean_full_warehouse).toBeFalsy()
    const enabled = { ...initial, clean_full_warehouse: true }
    expect(auctionSummary(enabled)).toContain('含旧库存')
    expect(changeAuctionMode('profit', enabled).clean_full_warehouse).toBe(true)
    expect(changeAuctionMode('dividend', enabled).clean_full_warehouse).toBeFalsy()
    for (const policy of ['sell_all', 'protect'] as const) {
      const next = changeRedPolicy(enabled, policy)
      expect(next.clean_full_warehouse).toBeFalsy()
      expect(changeRedPolicy(next, 'keep_all').clean_full_warehouse).toBeFalsy()
    }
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
    expect(auctionSummary({ spend_limit: 50000 })).toBe('未启用匹配 · 不支出')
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

describe('高级策略', () => {
  it('未覆盖时跟随模式与会场，零加价可以单独保留', () => {
    expect(strategyDefaults({ mode: 'red' })).toEqual({
      defense_bid: 600000, heart_bonus: 250000, wave_bonus: 990000, protect_red_min: 500000,
    })
    expect(strategyDefaults({ mode: 'profit', venue: '珊瑚场' })).toMatchObject({
      defense_bid: 180000, heart_bonus: 150000, wave_bonus: 600000,
    })
    const overrides = {
      defense_bid: 800000, heart_bonus: 0, wave_bonus: 750000,
      protect_red_min: 300000, bid_aggressiveness: 'aggressive',
    } as const
    const config = changeAuctionMode('red', { mode: 'profit', ...overrides })
    expect(config).toMatchObject(overrides)
    expect(auctionSummary(config)).toContain('激进防守')
    expect(auctionSummary(config)).toContain('留红门槛 300,000')
    expect(changeRedPolicy(config, 'keep_all').protect_red_min).toBeUndefined()
    for (const key of Object.keys(overrides))
      expect(changeAuctionMode('dividend', config)).not.toHaveProperty(key)
  })
})
