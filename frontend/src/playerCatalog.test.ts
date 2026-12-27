import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import type { ModuleCatalog } from './plans'
import { noticeGuide, noticeKey, presetAvailable, presetModules, presetSlots, unreadNotices, withPresetTarget,
  type Notice, type Preset } from './playerCatalog'
import { createSlot, type WeekPlan } from './weekPlan'

const catalog = { modules: [
  { kind:'stamina', available:true }, { kind:'mail', available:true }, { kind:'anomaly_chess', available:false },
] } as ModuleCatalog

const preset: Preset = {
  id:'weekend', name:'周末', description:'领取邮件，再清体力', audience:'周末集中补进度',
  weekdays:[6,7], modules:[{kind:'mail'}, {kind:'stamina', params:{auto_weekly_first:true, stamina_budget:100}}],
}
function weekFixture() {
  const week = { base:{ timezone:'Asia/Shanghai' }, slots:[],
    module_defaults:{ cloud_check:{cloud:{}}, stamina:{stamina_budget:200, stamina_reserve:10, weekly:{targets:['A']}} },
  } as unknown as WeekPlan
  const existing = createSlot(week, 6)
  existing.automatic = true
  existing.time = '08:30'
  week.slots.push(existing)
  return week
}

describe('推荐预设', () => {
  it('把九套官网方案分别套用到临时清单和 25 个独立手动时段', () => {
    const file = new URL('../../src/cloud_nte/web/builtin_presets.json', import.meta.url)
    const presets = JSON.parse(readFileSync(file, 'utf8')).presets as Preset[]
    const kinds = new Set(presets.flatMap(p => p.modules.map(m => m.kind)))
    const available = { modules: [...kinds].map(kind => ({ kind, available:true })) } as ModuleCatalog
    const week = weekFixture()
    const before = JSON.stringify(week)
    expect(presets.map(p => p.id)).toEqual([
      'free-pc-daily', 'free-pc-sunday', 'free-nas-daily', 'free-nas-sunday',
      'pass-daily', 'pass-showcase', 'auction-collection', 'volleyball-weekly', 'city-vitality-fast',
    ])
    const all = presets.flatMap(p => {
      const slots = presetSlots(p, week, available)
      const temporary = presetModules(p, week, available)
      expect(slots.map(s => s.weekday)).toEqual(p.weekdays)
      expect(temporary.map(m => m.kind)).toEqual(p.modules.map(m => m.kind))
      for (const slot of slots) {
        expect(slot).toMatchObject({name:p.name, enabled:true, automatic:false, time:null})
        expect(slot.modules.map(m => m.kind)).toEqual(p.modules.map(m => m.kind))
        expect(slot.modules.map(m => m.params)).toEqual(temporary.map(m => m.params))
      }
      return slots
    })
    expect(all).toHaveLength(25)
    const ids = all.flatMap(slot => [slot.id, ...slot.modules.map(m => m.id)])
    expect(new Set(ids).size).toBe(ids.length)
    expect(JSON.stringify(week)).toBe(before)
  })
  it('允许在套用时统一选择游戏内培养或账号目标，保留预算和原始方案', () => {
    const week = weekFixture()
    Object.assign(week.module_defaults.stamina, {
      auto_weekly_first:false, prefer_game_cultivation:false, default_targets:[{target_name:'目标'}],
    })
    const before = JSON.stringify(preset)
    const targets = {recommended:[true,false], cultivation:[false,true], account:[false,false]}
    for (const mode of ['recommended', 'cultivation', 'account'] as const) {
      const draft = withPresetTarget(preset, mode)
      const params = presetModules(draft, week, catalog)[1].params
      expect([params.auto_weekly_first, params.prefer_game_cultivation]).toEqual(targets[mode])
      expect(params).toMatchObject({stamina_budget:100, stamina_reserve:10, default_targets:[{target_name:'目标'}]})
      for (const slot of presetSlots(draft, week, catalog)) expect(slot.modules[1].params).toEqual(params)
    }
    expect(JSON.stringify(preset)).toBe(before)
  })
  it('creates independent manual drafts without changing overlapping schedules, defaults or the preview', () => {
    const week = weekFixture()
    const before = JSON.stringify(week)
    const slots = presetSlots(preset, week, catalog)
    expect(slots.map(slot=>slot.weekday)).toEqual([6,7])
    expect(slots.every(s=>!s.automatic && s.time === null && s.enabled)).toBe(true)
    expect(new Set(slots.flatMap(s=>[s.id, ...s.modules.map(m=>m.id)])).size).toBe(6)
    expect(slots[0].modules[1].params).toMatchObject({stamina_budget:100, stamina_reserve:10, auto_weekly_first:true})
    slots[0].modules[1].params.weekly.targets.push('B')
    expect(slots[1].modules[1].params.weekly.targets).toEqual(['A'])
    expect(JSON.stringify(week)).toBe(before)
    const temporary = presetModules(preset, week, catalog)
    expect(temporary.map(m=>m.kind)).toEqual(['mail','stamina'])
    expect(temporary[0].id).not.toBe(slots[0].modules[0].id)
    expect(JSON.stringify(week)).toBe(before)
  })
  it('blocks a missing or expired module instead of creating a partial plan', () => {
    const unavailable = { ...preset, modules:[...preset.modules, {kind:'anomaly_chess' as const}] }
    expect(presetAvailable(unavailable, catalog)).toBe(false)
    expect(() => presetSlots(unavailable, weekFixture(), catalog)).toThrow('不可用')
    expect(presetAvailable(preset, { ...catalog, modules:[] })).toBe(false)
  })
})

const info: Notice = { id:'event', title:'更新', message:'限时活动', level:'info',
  starts_at:'2026-01-01T00:00:00Z', ends_at:'2027-01-01T00:00:00Z' }
describe('版本公告', () => {
  it('prioritizes maintenance, hides read messages and reopens edited messages', () => {
    const warning: Notice = { ...info, id:'maintenance', level:'warning' }
    expect(unreadNotices([info,warning],[])).toEqual([warning, info])
    expect(unreadNotices([info,warning],[noticeKey(info),noticeKey(warning)])).toEqual([])
    const updated = {...warning, message:'延期'}
    expect(unreadNotices([updated],[noticeKey(warning)])).toEqual([updated])
  })
  it('links only to a relative path on the handbook', () => {
    expect(noticeGuide('guide/week.html')).toBe('https://cloudnte.netlify.app/guide/week.html')
    for (const path of ['javascript:alert(1)', '//evil.invalid', '../guide', 'x?y', null]) {
      expect(noticeGuide(path)).toBeUndefined()
    }
  })
})
