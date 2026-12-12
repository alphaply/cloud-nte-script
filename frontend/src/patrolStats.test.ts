import { describe, expect, it } from 'vitest'
import { materialRows, type PatrolDay } from './patrolStats'

const days: PatrolDay[] = [
  {
    game_date: '2026-12-11', material_drops: { 甲硬币: 150, 晦暗掠影: 2 },
    patrols: {
      v1: { completed: 1, materials: { 甲硬币: 50 }, unread: 0, audited_rows: 0 },
      v2: { completed: 1, materials: { 甲硬币: 100, 晦暗掠影: 2 }, unread: 0, audited_rows: 1 },
    },
  },
  {
    game_date: '2026-12-12', material_drops: { 甲硬币: 4104, 茫昧絮语: 6 },
    patrols: { v2: { completed: 0, materials: { 甲硬币: 4104, 茫昧絮语: 6 }, unread: 0, audited_rows: 0 } },
  },
]

describe('巡线素材', () => {
  it('按游戏日和统计周加总实收，保留部分完成轮', () => {
    expect(materialRows(days, '2026-12-12', 'all')).toEqual([
      { name: '甲硬币', day: 4104, total: 4254 },
      { name: '茫昧絮语', day: 6, total: 6 },
      { name: '晦暗掠影', day: null, total: 2 },
    ])
  })
  it('版本筛选同时作用于当日和整周', () => {
    expect(materialRows(days, '2026-12-12', 'v1')).toEqual([{ name: '甲硬币', day: null, total: 50 }])
    expect(materialRows(days, '2026-12-11', 'v2')[0]).toEqual({ name: '甲硬币', day: 100, total: 4204 })
  })
  it('保留校正后的零值，空周返回空表', () => {
    expect(materialRows([{ game_date: '2026-12-12', material_drops: { 旧材料: 0 } }], '2026-12-12', 'all'))
      .toEqual([{ name: '旧材料', day: 0, total: 0 }])
    expect(materialRows([], '2026-12-12', 'all')).toEqual([])
  })
})
