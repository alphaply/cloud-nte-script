import type { ModuleDefinition } from './plans'

export const frequencies = { all: '全部', daily: '日常', weekly: '每周几次', optional: '按需' } as const
export type ModuleFrequency = keyof typeof frequencies

// Alternate entry points refer to the same module. They never create a second task type.
const groups: Record<string, ModuleFrequency[]> = {
  stamina: ['daily', 'weekly'],
  pearls: ['weekly'],
  auction: ['optional'],
  redeem: ['optional'],
  volleyball: ['weekly', 'optional'],
  city_vitality: ['optional'],
  heist: ['optional'],
  overworld: ['optional'],
  overworld_v2: ['optional'],
  anomaly_chess: ['optional'],
  trackless_realm: ['optional'],
}

export function frequencyHint(kind: string, group: ModuleFrequency) {
  if (kind === 'stamina' && group === 'weekly') return '异象巡礼 · 在清体力里设置周本'
  if (kind === 'volleyball') return group === 'optional' ? '可在设置里选择闯关或练级' : '周赛建议每周一次，可打多局'
  if (kind === 'pearls') return '建议周三、周六收取'
  if (kind === 'auction') return '无本分红、盈利优先或红品优先'
  if (kind === 'anomaly_chess') return '分解者最强之盾或棉绒绒最强之矛蓝图'
  if (kind === 'trackless_realm') return '特别路线自动补星 · 跳过满星 · 默认沿用原队、不加 Buff'
  return ''
}

export function filterModules(defs: ModuleDefinition[], group: ModuleFrequency, search: string) {
  const query = search.trim().toLowerCase()
  return defs.filter(def => {
    if (!query) return group === 'all' || (groups[def.kind] ?? ['daily']).includes(group)
    return [def.name, def.help?.summary, def.requirement, def.notice,
      frequencyHint(def.kind, 'weekly'), frequencyHint(def.kind, 'optional')]
      .join(' ').toLowerCase().includes(query)
  })
}
