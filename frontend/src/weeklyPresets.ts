import type { ModuleCatalog } from './plans'
import { presetSlots, withPresetTarget, type Preset, type PresetTarget } from './playerCatalog'
import type { WeekPlan, WeekSlot } from './weekPlan'

export type PresetChoice = Pick<Preset, 'id' | 'name' | 'audience' | 'description'> & { parts: Preset[] }

const dailyParts: Record<string, { days: number[]; extras: string[] }> = {
  'free-pc-daily':   { days: [1,2,3,4,5,6], extras: ['gifts'] },
  'free-pc-sunday':  { days: [7], extras: ['pearls', 'gifts', 'volleyball'] },
  'free-nas-daily':  { days: [1,2,3,4,5,6], extras: [] },
  'free-nas-sunday': { days: [7], extras: ['pearls', 'volleyball'] },
  'pass-daily':      { days: [1,2,4,5,7], extras: ['courier', 'gifts', 'bagel', 'overworld_v2'] },
  'pass-showcase':   { days: [3,6], extras: ['courier', 'pearls', 'gifts', 'bagel', 'overworld_v2'] },
}

function freePlanEstimate(daily: number, sunday: number) {
  const total = (daily * 6 + sunday).toFixed(1)
  return `周一至周六每天约 ${daily} 分钟\n周日约 ${sunday} 分钟，全周约 ${total} 分钟`
}

const weeklyChoices = [
  {
    ids: ['free-pc-daily', 'free-pc-sunday'], name: '零氪 · PC',
    audience: freePlanEstimate(10.8, 26.6),
    description: '周日改跑周常，收展柜、打排球。请核对免费时长和赠礼库存。',
  },
  {
    ids: ['free-nas-daily', 'free-nas-sunday'], name: '零氪 · NAS',
    // NAS weekdays include the added 0.6-minute code check. Sunday's estimate already included it.
    audience: freePlanEstimate(11.4, 29.7),
    description: '省去赠礼和物流。周日改跑周常，收展柜、打排球。请核对免费时长。',
  },
  {
    ids: ['pass-daily', 'pass-showcase', 'volleyball-weekly'], name: '畅玩卡',
    audience: '周一排球单独跑，周三、周六收展柜收益',
    description: '周一分两次运行，避免连续超过 1 小时。展柜不竞价。赠礼消耗库存，呗果会公开发帖。',
  },
]

// Match the same pack by ID, weekday coverage and module set. A custom or
// incomplete pack must never be completed with fragments from another source.
function matches(part: Preset, days: number[], kinds: string[]) {
  return days.length === part.weekdays.length && days.every(d => part.weekdays.includes(d))
    && kinds.length === part.modules.length && kinds.every(k => part.modules.some(m => m.kind === k))
}

function dailyPart(part: Preset): Preset | undefined {
  if (!Object.hasOwn(dailyParts, part.id)) return
  const rule = dailyParts[part.id]
  const kinds = ['cloud_check', 'mail', 'stamina', 'coffee', 'furniture', ...rule.extras, 'activity_rewards']
  if (part.id !== 'free-nas-daily' || part.modules.some(m => m.kind === 'redeem')) kinds.push('redeem')
  if (!matches(part, rule.days, kinds)) return
  const middle = part.modules.filter(m => !['cloud_check', 'redeem', 'mail', 'activity_rewards'].includes(m.kind))
  return { ...part, modules: [
    { kind: 'cloud_check' }, { kind: 'redeem' }, { kind: 'mail' }, ...middle, { kind: 'activity_rewards' },
  ] }
}

export function presetChoices(presets: Preset[]): PresetChoice[] {
  const known = new Map<string, Preset>()
  const hidden = new Set<string>()
  for (const part of presets) {
    if (part.id === 'auction-collection' && matches(part, [3,6], ['pearls', 'auction'])) hidden.add(part.id)
    if (part.id === 'volleyball-weekly' && matches(part, [1], ['volleyball'])) {
      known.set(part.id, { ...part, name: '排球周常联赛 · 错峰' })
      hidden.add(part.id)
    }
    const daily = dailyPart(part)
    if (daily) known.set(part.id, daily)
  }
  const choices: PresetChoice[] = []
  for (const { ids, ...choice } of weeklyChoices) {
    if (!ids.every(id => known.has(id))) continue
    choices.push({ ...choice, id: ids[0], parts: ids.map(id => known.get(id)!) })
    ids.forEach(id => hidden.add(id))
  }
  for (const p of presets) {
    if (!hidden.has(p.id)) choices.push({ ...p, parts: [known.get(p.id) ?? p] })
  }
  return choices
}

function hasDaily(slot: WeekSlot) {
  const kinds = new Set(slot.modules.map(m => m.kind))
  return kinds.has('cloud_check') && kinds.has('stamina') && kinds.has('activity_rewards')
    && (kinds.has('mail') || kinds.has('coffee'))
}

// The picker renders and commits these very slots. No existing slot is edited,
// even when it has been renamed, timed, or given custom module parameters.
export function presetDraft(choice: PresetChoice, week: WeekPlan, catalog: ModuleCatalog,
  target: PresetTarget, immediate = false) {
  const planned = choice.parts.flatMap(p => presetSlots(withPresetTarget(p, target), week, catalog))
    .sort((a, b) => a.weekday - b.weekday)
  if (immediate) return { slots: planned, skipped: [] }
  const weekly = choice.parts.length > 1
  const league = weekly && week.slots.find(s => s.enabled && s.modules.some(m =>
    m.enabled && m.kind === 'volleyball' && m.params.volleyball?.mode === 'weekly'))
  const skipped = new Set<number>()
  const slots: WeekSlot[] = []
  for (const slot of planned) {
    // A league may already run elsewhere in the week. Keep Sunday's other
    // modules and omit only the separate Monday slot for a pass holder.
    if (league) slot.modules = slot.modules.filter(m => m.kind !== 'volleyball')
    if (!slot.modules.length) continue
    const duplicate = week.slots.some(old => old.weekday === slot.weekday && (weekly
      ? hasDaily(slot) && hasDaily(old)
      : old.name === slot.name && old.modules.length === slot.modules.length
        && old.modules.every((m, i) => slot.modules[i].kind === m.kind)))
    if (duplicate) skipped.add(slot.weekday)
    else slots.push(slot)
  }
  return { slots, skipped: [...skipped], leagueDay: league ? league.weekday : undefined }
}
