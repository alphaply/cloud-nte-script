import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { cloneData, newModuleParams, type ModuleCatalog } from './plans'
import { presetAvailable, type Preset } from './playerCatalog'
import { sessionMinutes } from './presetMinutes'
import { presetChoices, presetDraft } from './weeklyPresets'
import { createSlot, moduleSummary, weekBody, type WeekPlan, type WeekSlot } from './weekPlan'

const file = new URL('../../src/cloud_nte/web/builtin_presets.json', import.meta.url)
const source = JSON.parse(readFileSync(file, 'utf8')).presets as Preset[]
const kinds = [...new Set(source.flatMap(p => p.modules.map(m => m.kind)))]
const catalog = { modules: kinds.map(kind => ({ kind, available: true })) } as ModuleCatalog
const common = {
  volleyball: { mode:'challenge', matches:3, weekly_matches:2, upgrade_talent:true, repeat_receive_pass:false,
    players:['a','b'], override_players:['c','d'] },
}
function account(): WeekPlan {
  return { base:{ timezone:'Asia/Shanghai' }, slots:[], default_timeout_minutes:52, module_defaults:{
    cloud_check:{cloud:{claim_daily:true}}, volleyball:cloneData(common),
    city_vitality:{ city:{ stage_name:'自选', afk_build_ready:false, prefer_fast_team:false, use_hammer:false, max_rounds:2, max_minutes:6 } },
    stamina:{ auto_weekly_first:false, prefer_game_cultivation:false, combat_team_slot:4,
      default_targets:[{target_name:'自选'}], stamina_budget:230, stamina_reserve:30, prefer_double_claim:false },
  } } as unknown as WeekPlan
}
const choices = presetChoices(source)
const days = [1,2,3,4,5,6,7]
const moduleKinds = (s: WeekSlot) => s.modules.map(m => m.kind)
const league = (s: WeekSlot) => s.modules.find(m => m.kind === 'volleyball')

describe('整周推荐预设', () => {
  it('按每个时段一次进场估时，周本只在周一加时', () => {
    const [free, pass] = choices
    expect(free.audience).toContain('PC 109.1 分钟')
    expect(free.audience).toContain('NAS 148.1 分钟')
    for (const text of ['600','720','105','4.1','43.1','14 周']) expect(free.description).toContain(text)
    expect(pass.audience).toContain('PC 237.1 分钟')
    expect(pass.audience).toContain('NAS 298.1 分钟')
    const minutes = (i: number) => presetDraft(choices[i], account(), catalog, 'recommended').slots.map(sessionMinutes)
    expect(minutes(0)).toEqual([[27.6,34.8], ...Array(5).fill([12.6,17.7]), [18.5,24.8]])
    expect(minutes(1)).toEqual([[33.6,41.7], [13.2,15.9], [30.6,38.7], [31.4,39.9],
      [30.6,38.7], [30.6,38.7], [31.4,39.9], [35.7,44.6]])
  })

  it('只按同源 ID、星期及模块分组，兼容旧缓存、已调整顺序的目录及独立方案', () => {
    expect(choices.map(c => c.name)).toEqual(['零氪 / 免费时长','98 元畅玩卡 · 全清','都市活力 1-1 速刷'])
    expect(choices.map(c => c.parts.map(p => p.id))).toEqual([
      ['free-monday','free-pc-daily','free-pc-sunday'],
      ['pass-monday','volleyball-weekly','pass-daily','pass-showcase','pass-sunday'], ['city-vitality-fast'],
    ])
    const next = cloneData(source).filter(p => !p.id.startsWith('free-pc-')).reverse()
    const nas = next.find(p => p.id === 'free-nas-daily')!
    nas.weekdays.reverse()
    nas.modules.splice(1, 0, {kind:'redeem'})
    const before = JSON.stringify(next)
    const fromCache = presetChoices(next)
    expect(fromCache.map(c => c.name)).toEqual(choices.map(c => c.name))
    expect(fromCache[0].audience).toEqual(choices[0].audience)
    const slots = presetDraft(fromCache[0], account(), catalog, 'recommended').slots
    expect(moduleKinds(slots[0]).filter(k => k === 'redeem')).toHaveLength(1)
    expect(slots[0].modules[3].params.stamina_budget).toBe(240)
    expect(JSON.stringify(next)).toEqual(before)
    const custom: Preset = { ...source[0], id:'constructor', modules:[{kind:'mail'}] }
    for (const pack of [
      [source[0], custom], [source[0], { ...source[1], weekdays:[1,7] }],
      [source[0], { ...source[1], modules:[{kind:'mail' as const}] }],
      [source[4], source[5]], [{ ...custom, id:'auction-collection' }, { ...custom, id:'volleyball-weekly' }],
    ]) {
      const result = presetChoices(pack)
      expect(result.map(c => c.id)).toEqual(pack.map(p => p.id))
      expect(result.every(c => c.parts.length === 1)).toBe(true)
    }
    expect(presetChoices([custom])[0].parts).toEqual([custom])
    expect(presetChoices([])).toEqual([])
  })

  it.each([0,1])('方案 %i 每日一次查云、兑换、邮件、清体、领奖，保留周日和错峰差异', index => {
    const week = account()
    const before = JSON.stringify([week, source])
    const choice = choices[index]
    const { slots } = presetDraft(choice, week, catalog, 'recommended')
    const isPass = index === 1
    const daily = slots.filter(s => moduleKinds(s).includes('stamina'))
    expect(slots).toHaveLength(isPass ? 8 : 7)
    expect(daily.map(s => s.weekday)).toEqual(days)
    for (const slot of daily) {
      const sunday = slot.weekday === 7
      const weekly = slot.weekday === 1
      const extras = isPass
        ? ['courier', ...([3,6].includes(slot.weekday) ? ['pearls'] : []), ...(sunday ? ['city_vitality'] : []), 'gifts', 'overworld_v2']
        : [...(sunday ? ['pearls'] : []), 'courier', ...(weekly ? ['volleyball'] : []), ...(sunday ? ['city_vitality'] : [])]
      if (sunday) {
        const city = slot.modules[moduleKinds(slot).indexOf('courier') + 1]
        expect(city.params.city).toMatchObject({ stage_name:'1-1', afk_build_ready:true, prefer_fast_team:true,
          use_hammer:true, max_rounds:10, max_minutes:30 })
      }
      expect(moduleKinds(slot)).toEqual(['cloud_check','redeem','mail','stamina','coffee','furniture', ...extras,'activity_rewards'])
      expect(slot.modules[3].params).toMatchObject({
        auto_weekly_first:weekly, prefer_game_cultivation:!weekly, prefer_double_claim:true,
        stamina_budget:240, stamina_reserve:0, combat_team_slot:4, default_targets:[{target_name:'自选'}],
      })
    }
    const withLeague = slots.filter(league)
    expect(withLeague.map(s => s.weekday)).toEqual([1])
    if (isPass) expect(moduleKinds(withLeague[0])).toEqual(['volleyball'])
    const item = league(withLeague[0])!
    expect(item.params.volleyball).toEqual({ ...common.volleyball, mode:'weekly', weekly_matches:null })
    expect(moduleSummary(item)).toBe('周常联赛 · 打完本周赛程 · 自动提才能')
    expect(slots.every(s => !s.automatic && s.enabled && s.time === null && s.inherit_timeout && s.timeout_seconds === 52*60)).toBe(true)
    const ids = slots.flatMap(s => [s.id, ...s.modules.map(m => m.id)])
    expect(new Set(ids).size).toBe(ids.length)
    const saved = JSON.parse(JSON.stringify(weekBody({...week,slots})))
    expect(league(saved.slots.find(league))!.params).toEqual(item.params)
    item.params.volleyball.players.reverse()
    daily[0].modules[3].params.default_targets[0].target_name = '临时目标'
    expect(daily[1].modules[3].params.default_targets[0].target_name).toBe('自选')
    expect(JSON.stringify([week,source])).toEqual(before)
  })

  it('切换清体目标应用全周且不丢推荐预算和个人设置，特殊日不可用就不追加残缺方案', () => {
    for (const choice of choices.slice(0,2)) {
      for (const target of ['cultivation', 'account'] as const) {
        const slots = presetDraft(choice, account(), catalog, target).slots
        const stamina = slots.flatMap(s => s.modules.filter(m => m.kind === 'stamina'))
        expect(stamina).toHaveLength(7)
        for (const m of stamina) expect(m.params).toMatchObject({ auto_weekly_first:false,
          prefer_game_cultivation:target === 'cultivation', stamina_budget:240, stamina_reserve:0,
          prefer_double_claim:true, combat_team_slot:4, default_targets:[{target_name:'自选'}] })
      }
      const missing = { ...catalog, modules:catalog.modules.filter(m => m.kind !== 'volleyball') }
      expect(choice.parts.every(p => presetAvailable(p, missing))).toBe(false)
      expect(() => presetDraft(choice, account(), missing, 'recommended')).toThrow('不可用')
    }
    const city = presetDraft(choices[2], account(), catalog, 'recommended').slots
    expect(city[0].modules[0].params.city.afk_build_ready).toBe(false)
    expect(city.map(s => [s.weekday, moduleKinds(s)])).toEqual([[6, ['city_vitality']]])
  })

  it('保留原排班和修改过的参数，只补缺日，已有联赛不重排，临时预览不受排班限制', () => {
    const week = account()
    const [pc, pass, city] = choices
    const old = presetDraft(pc, week, catalog, 'recommended').slots
    old[0].name = '自选日常'
    old[0].time = '09:30'
    old[0].automatic = true
    old[0].modules[3].params.stamina_budget = 80
    const extra = { ...createSlot(week, 2), name:old[1].name, automatic:true, time:'20:00' }
    week.slots = [extra, old[0], old[6]]
    const before = JSON.stringify(week)
    const draft = presetDraft(pc, week, catalog, 'account')
    expect(draft.slots.map(s => s.weekday)).toEqual([2,3,4,5,6])
    expect(draft.skipped).toEqual([1,7])
    expect(presetDraft(pass, week, catalog, 'recommended').leagueDay).toBe(1)
    expect(presetDraft(pass, week, catalog, 'recommended').slots.filter(league)).toHaveLength(0)
    expect(JSON.stringify(week)).toBe(before)
    week.slots.push(...draft.slots)
    for (const choice of [pc,pass]) expect(presetDraft(choice, week, catalog, 'recommended').slots).toEqual([])
    expect(presetDraft(pass, week, catalog, 'recommended', 'immediate').slots).toHaveLength(8)
    week.slots.push(...presetDraft(city, week, catalog, 'recommended').slots)
    expect(presetDraft(city, week, catalog, 'recommended').slots).toEqual([])
  })

  it('替换仅返回完整新周，忽略原有定时、停用和联赛，退出预览不改变账号', () => {
    const week = account()
    for (const [from, to] of [[0,1],[1,0]]) {
      week.slots = presetDraft(choices[from], account(), catalog, 'recommended').slots
      week.slots[0].automatic = true
      week.slots[0].time = '09:30'
      week.slots[2].enabled = false
      const before = JSON.stringify(week)
      expect(presetDraft(choices[to], week, catalog, 'recommended').slots).toEqual([])
      const draft = presetDraft(choices[to], week, catalog, 'recommended', 'replace')
      expect(draft.slots).toHaveLength(to === 1 ? 8 : 7)
      expect(draft.slots.filter(league)).toHaveLength(1)
      expect(draft.skipped).toEqual([])
      expect(draft.slots.every(s => s.enabled && !s.automatic && !s.time)).toBe(true)
      expect(JSON.stringify(week)).toBe(before)
    }
  })

  it('周一单独联赛不被当作日常，已有自动闯关保留原样，不阻止首次推荐周赛', () => {
    const week = account()
    const match = { ...createSlot(week, 1), modules:[{id:'a',kind:'volleyball',enabled:true,params:cloneData(common)}] }
    week.slots.push(match)
    expect(presetDraft(choices[0], week, catalog, 'recommended').slots.filter(league)).toHaveLength(1)
    const pass = presetDraft(choices[1], week, catalog, 'recommended').slots
    expect(pass.filter(s => s.weekday === 1)).toHaveLength(2)
    expect(match.modules[0].params).toEqual(common)
    week.slots.push(...pass)
    expect(presetDraft(choices[1], week, catalog, 'recommended')).toEqual({ slots:[], skipped:days, leagueDay:1 })
    week.slots = [pass.find(league)!]
    const free = presetDraft(choices[0], week, catalog, 'recommended')
    expect(free.leagueDay).toBe(1)
    expect(free.slots).toHaveLength(7)
    expect(free.slots.filter(league)).toHaveLength(0)
  })

  it('不因同名短清单或已手动改成闯关的错峰时段漏掉周一日常和联赛', () => {
    const week = account()
    const planned = presetDraft(choices[1], week, catalog, 'recommended').slots
    const short = { ...planned[0], modules:planned[0].modules.filter(m =>
      ['cloud_check','stamina','activity_rewards'].includes(m.kind)) }
    const match = planned[1]
    match.modules[0].params = cloneData(common)
    week.slots = [short, match]
    const next = presetDraft(choices[1], week, catalog, 'recommended')
    expect(next.slots.filter(s => s.weekday === 1)).toHaveLength(2)
    expect(next.slots.filter(league)).toHaveLength(1)
    expect(match.modules[0].params).toEqual(common)
  })

  it('新排球默认打完联赛，复制阵容且不修改常用配置', () => {
    const fresh = newModuleParams('volleyball', common)
    expect(fresh.volleyball).toEqual({ ...common.volleyball, mode:'weekly', weekly_matches:null })
    fresh.volleyball.players.pop()
    expect(common.volleyball).toMatchObject({ mode:'challenge', weekly_matches:2, players:['a','b'] })
  })
})
