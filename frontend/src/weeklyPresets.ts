import type { ModuleCatalog } from './plans'
import { presetSlots, withPresetTarget, type Preset, type PresetTarget } from './playerCatalog'
import { weeklyEstimate } from './presetMinutes'
import type { WeekPlan, WeekSlot } from './weekPlan'

export type PresetChoice = Pick<Preset, 'id' | 'name' | 'audience' | 'description'> & { parts: Preset[] }
type Kind = Preset['modules'][number]['kind']
const start: Kind[] = ['cloud_check', 'redeem', 'mail', 'stamina', 'coffee', 'furniture']

// The schema 2 site still publishes the old PC/NAS fragments for older clients.
// Only project a complete, recognizable group from this single response.
// Unknown and incomplete recommendations remain independent.
function matches(part: Preset | undefined, days: number[], kinds: Kind[]): part is Preset {
  return !!part && days.length === part.weekdays.length && days.every(d => part.weekdays.includes(d))
    && kinds.length === part.modules.length && kinds.every(k => part.modules.some(m => m.kind === k))
}

function daily(part: Preset | undefined, days: number[], ...extras: Kind[]) {
  const base = part?.id === 'free-nas-daily' && !part.modules.some(m => m.kind === 'redeem')
    ? start.filter(k => k !== 'redeem') : start
  return matches(part, days, [...base, ...extras, 'activity_rewards']) ? part : undefined
}

function routine(source: Preset, id: string, name: string, weekdays: number[], ...afterFurniture: Kind[]): Preset {
  const monday = weekdays.includes(1)
  const kinds: Kind[] = [...start, ...afterFurniture, 'activity_rewards']
  const modules = kinds.map(kind => {
    const original = source.modules.find(m => m.kind === kind)
    if (kind !== 'stamina') return original ?? { kind }
    return { kind, params: {
      ...original?.params, auto_weekly_first: monday, prefer_game_cultivation: !monday,
      stamina_budget: 240, stamina_reserve: 0, prefer_double_claim: true,
    } }
  })
  return { ...source, id, name, weekdays, modules }
}

export function presetChoices(presets: Preset[]): PresetChoice[] {
  const byId = new Map(presets.map(p => [p.id, p]))
  const choices: PresetChoice[] = []
  const hidden = new Set<string>()
  let free: { base: Preset; sunday: Preset } | undefined
  for (const device of ['pc', 'nas']) {
    const extras: Kind[] = device === 'pc' ? ['gifts'] : []
    const base = daily(byId.get(`free-${device}-daily`), [1,2,3,4,5,6], ...extras)
    const sunday = daily(byId.get(`free-${device}-sunday`), [7], 'pearls', ...extras, 'volleyball')
    if (base && sunday) {
      free ??= { base, sunday }
      hidden.add(base.id)
      hidden.add(sunday.id)
    }
  }
  if (free) {
    const { base, sunday } = free
    const parts = [
      routine(base, 'free-monday', '零氪 · 周本与排球', [1], 'courier', 'volleyball'),
      routine(base, 'free-pc-daily', '零氪 · 日常', [2,3,4,5,6], 'courier'),
      routine(sunday, 'free-pc-sunday', '零氪 · 展柜与一咖舍 1-1', [7], 'pearls', 'courier', 'city_vitality'),
    ]
    choices.push({ id: base.id, name: '零氪 / 免费时长', parts, audience: weeklyEstimate(parts),
      description: '周一打周本和排球，周日收展柜、派物流后清剩余都市活力。新人初始 600 分钟，上限 720。每周领满 105 分钟，PC 每周净用 4.1 分钟，可跑两年以上，NAS 净用 43.1 分钟，约 14 周。畅玩卡期间每天照领，7 天最多补回 105 分钟。' })
  }
  const base = daily(byId.get('pass-daily'), [1,2,4,5,7], 'courier', 'gifts', 'bagel', 'overworld_v2')
  const showcase = daily(byId.get('pass-showcase'), [3,6], 'courier', 'pearls', 'gifts', 'bagel', 'overworld_v2')
  const league = byId.get('volleyball-weekly')
  if (matches(league, [1], ['volleyball'])) {
    hidden.add(league.id)
    if (base && showcase) {
      const extras: Kind[] = ['gifts', 'overworld_v2']
      const parts = [
        routine(base, 'pass-monday', '畅玩卡 · 周本与日常', [1], 'courier', ...extras),
        { ...league, name: '排球周常联赛 · 错峰' },
        routine(base, 'pass-daily', '畅玩卡 · 日常', [2,4,5], 'courier', ...extras),
        routine(showcase, 'pass-showcase', '畅玩卡 · 日常与展柜', [3,6], 'courier', 'pearls', ...extras),
        routine(base, 'pass-sunday', '畅玩卡 · 日常与一咖舍 1-1', [7], 'courier', 'city_vitality', ...extras),
      ]
      choices.push({ id: base.id, name: '98 元畅玩卡 · 全清', parts, audience: weeklyEstimate(parts),
        description: '每天赠礼、锄大地 v2，请核对礼物库存。周一排球单独错峰运行，避免 NAS 连跑超过 1 小时。周三、周六只收展柜收益，不竞价。周日物流后清剩余都市活力。' })
      hidden.add(base.id)
      hidden.add(showcase.id)
    }
  }
  if (matches(byId.get('auction-collection'), [3,6], ['pearls', 'auction'])) hidden.add('auction-collection')
  for (const p of presets) {
    if (!hidden.has(p.id)) choices.push({ ...p, parts: [p] })
  }
  return choices
}

function hasDaily(slot: WeekSlot) {
  const kinds = new Set(slot.modules.map(m => m.kind))
  return kinds.has('cloud_check') && kinds.has('stamina') && kinds.has('activity_rewards')
    && (kinds.has('mail') || kinds.has('coffee'))
}

// Preview and apply share these slots. Only append needs collision checks.
export function presetDraft(choice: PresetChoice, week: WeekPlan, catalog: ModuleCatalog,
  target: PresetTarget, mode: 'append' | 'replace' | 'immediate' = 'append') {
  const planned = choice.parts.flatMap(p => presetSlots(withPresetTarget(p, target), week, catalog))
    .sort((a, b) => a.weekday - b.weekday)
  const weekly = choice.parts.length > 1
  // Nested city settings are local only. A one-off preset still honors the
  // account's explicit opt-in, and no account defaults are changed here.
  if (weekly) {
    for (const slot of planned) {
      const city = slot.modules.find(m => m.kind === 'city_vitality')
      if (city) city.params.city = {
        mode: 'owner_selection', stage_name: '1-1', afk_build_ready: true, prefer_fast_team: true,
        use_hammer: true, max_rounds: 10, max_minutes: 30,
      }
    }
  }
  if (mode !== 'append') return { slots: planned, skipped: [] }
  const league = weekly && week.slots.find(s => s.enabled && s.modules.some(m =>
    m.enabled && m.kind === 'volleyball' && m.params.volleyball?.mode === 'weekly'))
  const skipped = new Set<number>()
  const slots: WeekSlot[] = []
  for (const slot of planned) {
    // A league may already run elsewhere in the week. Keep Monday's other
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
