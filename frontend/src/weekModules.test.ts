import { describe, expect, it } from 'vitest'
import { filterModules } from './moduleFrequency'
import { createSlot, createUniformWeekSlots, type WeekPlan } from './weekPlan'
import { gameWeekday, inspectDay, mergeWeekModule, moduleDays } from './weekModules'

const week = {
  slots: [], base: { refresh_hour: 4 }, module_defaults: { cloud_check: {}, stamina: { stamina_budget: 180 } },
} as unknown as WeekPlan

describe('按模块排一周', () => {
  it('新增排球默认联赛，手选模式、已有和恢复的玩法及阵容不变', () => {
    const params = { volleyball:{ mode:'challenge', weekly_matches:2, players:['a','b'] } }
    const base = { ...week, module_defaults:{ ...week.module_defaults, volleyball:params } }
    const days = moduleDays([], 'volleyball')
    days[0].selected = true
    const slots = mergeWeekModule(base, 'volleyball', days)
    expect(slots[0].modules[0].params.volleyball).toEqual({ mode:'weekly', weekly_matches:null, players:['a','b'] })
    const explicit = {volleyball:{mode:'experience'}}
    const edited = mergeWeekModule(base, 'volleyball', days, explicit)
    expect(edited[0].modules[0].params).toEqual(explicit)
    edited[0].modules[0].enabled = false
    const restore = moduleDays(edited, 'volleyball')
    restore[0].selected = true
    const restored = mergeWeekModule({...base,slots:edited}, 'volleyball', restore)
    expect(restored[0].modules[0].params).toEqual(explicit)
    expect(params.volleyball.mode).toBe('challenge')
  })

  it('仅新建竞拍模块默认为免费一局，已有时段不升级为实际匹配', () => {
    const inactive = { auction: { mode: 'observe', spend_limit: 100_000 } }
    const base = { ...week, module_defaults: { ...week.module_defaults, auction: inactive } }
    const choices = moduleDays([], 'auction')
    choices[0]!.selected = true
    const slots = mergeWeekModule(base, 'auction', choices)
    const item = slots[0]!.modules[0]!
    expect(item.params.auction).toMatchObject({ mode: 'dividend', max_matches: 1, spend_limit: 0 })
    expect(inactive.auction.mode).toBe('observe')
    item.params = inactive
    const days = moduleDays(slots, 'auction')
    days[1]!.selected = true
    const updated = mergeWeekModule({ ...base, slots }, 'auction', days)
    expect(updated[0]!.modules[0]!.params).toEqual(inactive)
    expect(updated[1]!.modules[0]!.params.auction.mode).toBe('dividend')
  })

  it('按频率提供多入口，跨组搜索每个模块只显示一次', () => {
    const defs = ['stamina','pearls','auction','volleyball','heist','coffee'].map(kind => ({ kind, name:kind, fields:[] }))
    const keys = (group: Parameters<typeof filterModules>[1], query = '') =>
      filterModules(defs, group, query).map(m => m.kind)
    expect(keys('daily')).toEqual(['stamina','coffee'])
    expect(keys('weekly')).toEqual(['stamina','pearls','volleyball'])
    expect(keys('optional')).toEqual(['auction','volleyball','heist'])
    expect(keys('optional',' 周本 ')).toEqual(['stamina'])
    expect(keys('all')).toHaveLength(defs.length)
  })

  it('自动领兑换码只在按需模块中提供，不加入默认日常', () => {
    const defs = [{ kind: 'redeem', name: '自动领兑换码', fields: [] }]
    expect(filterModules(defs, 'optional', '')).toEqual(defs)
    expect(filterModules(defs, 'daily', '')).toEqual([])
    expect(createUniformWeekSlots(week).flatMap(s => s.modules.map(m => m.kind))).not.toContain('redeem')
    const choices = moduleDays([], 'redeem')
    choices[0].selected = true
    expect(mergeWeekModule(week, 'redeem', choices)[0].modules[0]).toMatchObject({ kind: 'redeem', params: {} })
  })

  it('只创建手动时段，重复应用不会增项，各天的参数独立', () => {
    const choices = moduleDays([], 'stamina')
    choices[2].selected = choices[5].selected = true
    const slots = mergeWeekModule(week, 'stamina', choices)
    expect(slots.map(s => s.weekday)).toEqual([3,6])
    expect(slots.every(s => !s.automatic && s.modules.length === 1)).toBe(true)
    expect(mergeWeekModule({...week,slots}, 'stamina', moduleDays(slots, 'stamina'))).toEqual(slots)
    slots[0].modules[0].params.stamina_budget = 15
    expect(slots[1].modules[0].params.stamina_budget).toBe(180)
    expect(week.module_defaults.stamina.stamina_budget).toBe(180)
  })

  it('保留旧顺序和参数，统一设置只作用于选中的日期', () => {
    const slots = createUniformWeekSlots(week)
    const choices = moduleDays(slots, 'stamina')
    choices[1].selected = false
    const result = mergeWeekModule({...week,slots}, 'stamina', choices, { stamina_budget:80 })
    expect(result[0].modules.map(m => m.id)).toEqual(slots[0].modules.map(m => m.id))
    expect(result[0].modules[4].params.stamina_budget).toBe(80)
    expect(result[1].modules[4]).toMatchObject({ enabled:false, params:{ stamina_budget:180 } })
    expect(slots[1].modules[4].enabled).toBe(true)
    choices[1].selected = true
    const restored = mergeWeekModule({...week,slots:result}, 'stamina', choices)
    expect(restored[1]).toEqual(slots[1])
    expect(restored[0]).toEqual(result[0])
    const withPearls = mergeWeekModule({...week,slots}, 'pearls', choices)
    expect(withPearls[0].modules.slice(-2).map(m => m.kind)).toEqual(['pearls','activity_rewards'])
  })

  it('多个时段要求明确选择，已有重复项锁定，停用时段不动', () => {
    const slots = [createSlot(week,1), createSlot(week,1), {...createSlot(week,2),enabled:false}]
    const choices = moduleDays(slots, 'pearls')
    choices[0].selected = choices[1].selected = true
    expect(inspectDay(slots,'pearls',choices[0],false).error).toContain('选择时段')
    expect(() => mergeWeekModule({...week,slots},'pearls',choices)).toThrow()
    choices[0].slotId = slots[1].id
    const updated = mergeWeekModule({...week,slots},'pearls',choices)
    expect(updated).toHaveLength(4)
    expect(updated[0]).toEqual(slots[0])
    expect(updated[1].modules[1].kind).toBe('pearls')
    expect(updated[2]).toEqual(slots[2])
    expect(moduleDays(updated, 'pearls')[0].slotId).toBe(slots[1].id)
    const duplicate = moduleDays(updated,'cloud_check')
    expect(duplicate[0].locked).toBe(true)
    expect(mergeWeekModule({...week,slots:updated}, 'cloud_check', duplicate, { changed:true })).toEqual(updated)
  })

  it('移出最后一项时保留时间并关闭定时，凌晨使用前一个游戏日', () => {
    const slot = {...createSlot(week,1),automatic:true,time:'03:59'}
    expect(gameWeekday(slot)).toBe(7)
    expect(gameWeekday({...slot,time:'04:00'})).toBe(1)
    const choices = moduleDays([slot],'cloud_check')
    choices[0].selected = false
    const [next] = mergeWeekModule({...week,slots:[slot]},'cloud_check',choices)
    expect(next).toMatchObject({ automatic:false,time:'03:59', modules:[{enabled:false}] })
    expect(gameWeekday(next)).toBe(1)
  })
})
