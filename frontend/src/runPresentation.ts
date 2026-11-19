import type { RunEvent } from './api'

export function diagnosticEvent(event: RunEvent): boolean {
  if (['error', 'warning'].includes(event.level)) return false
  return event.level === 'debug' || event.message === '运行指标' ||
    !!event.details.runtime_metrics || !!event.details.combat_event ||
    event.message.startsWith('排轴输入：')
}

// Keep every milestone and battle summary; cap only verbose samples in memory.
export function mergeRunEvents(current: RunEvent[], incoming: RunEvent[]): RunEvent[] {
  const byId = new Map(current.map(event => [event.id, event]))
  for (const event of incoming) byId.set(event.id, event)
  const ordered = [...byId.values()].sort((a, b) => a.id - b.id)
  let diagnostics = 0
  return ordered.reverse().filter(event => !diagnosticEvent(event) || ++diagnostics <= 200).reverse()
}

export async function loadRunEvents(
  read: (after: number) => Promise<RunEvent[]>,
  current: () => boolean,
  update: (events: RunEvent[]) => void,
): Promise<number | null> {
  let after = 0
  while (current()) {
    const batch = await read(after)
    if (!current()) return null
    update(batch)
    if (!batch.length) return after
    const next = batch[batch.length - 1]!.id
    if (next <= after) throw new Error('运行日志游标未推进，请重新打开详情')
    after = next
    if (batch.length < 500) return after
  }
  return null
}

export function durationLabel(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const seconds = Math.max(0, Math.round(value))
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

type HeistHealth = {
  before?: Record<string, {hp:number | null;hp_max:number | null}>
  after?: Record<string, {hp:number | null;hp_max:number | null}>
  heal_seconds?: number
  downs?: number[]
}
type HeistAttempt = {
  round?: number
  attempt?: number
  seconds?: number
  health?: HeistHealth
}
type HeistFailure = HeistAttempt & {
  code?: string
  phase?: string
  diagnostic?: {context?: {route?: {segment?: string}};message?: string}
}
type HeistRound = HeistAttempt & {
  heist_loot_value?: number | null
  settlement_evidence?: string
  reward_source?: string
  heist_cash?: number | null
  heist_coins?: number | null
  settled_at?: number
}

function heistPayout(rounds: HeistRound[], key: 'heist_cash' | 'heist_coins') {
  let total = 0, unread = 0
  for (const round of rounds) {
    const amount = round[key]
    if (typeof amount === 'number' && Number.isFinite(amount)) total += amount
    else unread++
  }
  return { total, unread, read: rounds.length - unread }
}

export function heistTotals(details: {
  rounds?: HeistRound[]
  failures?: HeistFailure[]
  started_at?: number
  elapsed_seconds?: number
}) {
  const rounds = (details.rounds || []).filter(round => round.reward_source === 'settlement')
  const summarize = (slice: HeistRound[]) => ({
    cleared: slice.length, cash: heistPayout(slice, 'heist_cash'), coins: heistPayout(slice, 'heist_coins'),
  })
  const started = details.started_at
  const firstHour = typeof started === 'number' && (details.elapsed_seconds ?? 0) >= 3600 &&
    rounds.every(round => typeof round.settled_at === 'number' && Number.isFinite(round.settled_at))
    ? summarize(rounds.filter(round => {
        const at = round.settled_at ?? 0
        return at >= started && at < started + 3600
      }))
    : null
  const attempts = [
    ...(details.rounds || []).map(row => ({...row, outcome:row.reward_source === 'settlement' ? '已撤离' : '历史结算', failure:''})),
    ...(details.failures || []).map(row => ({...row, outcome:'失败', failure:[row.diagnostic?.context?.route?.segment || row.phase, row.diagnostic?.message || row.code].filter(Boolean).join(' · ')})),
  ].sort((a,b) => (a.round ?? 0)-(b.round ?? 0) || (a.attempt ?? 1)-(b.attempt ?? 1))
  let streak = 0, longest = 0, cleared = 0
  const rows = attempts.map((row, i) => {
    if (row.outcome === '已撤离') {cleared++; streak++} else {streak=0}
    longest = Math.max(longest, streak)
    return {...row, cumulative:cleared/(i+1)}
  })
  return { ...summarize(rounds), firstHour, attempts:rows, longest,
    successRate:rows.length ? cleared/rows.length : null }

}

type CombatReport = { name: string; combat: Record<string, any> }
function combatKey(value: Record<string, any>): string {
  // Worker results may add entry/recovery metadata to the emitted summary.
  return JSON.stringify([value.elapsed_seconds, value.attack_clicks, value.skill_inputs, value.performance])
}

export function collectCombatReports(result: Record<string, any>, events: RunEvent[]): CombatReport[] {
  const reports: CombatReport[] = [], represented = new Map<string, number>()
  function add(value: any, name: string) {
    if (!value?.performance) return
    reports.push({ name, combat: value })
    const key = combatKey(value)
    represented.set(key, (represented.get(key) || 0) + 1)
  }
  function scan(value: any, name: string) {
    if (!value) return
    add(value.combat, name)
    for (const claim of value.claims || []) add(claim.combat, claim.target_name || name)
  }
  // Exception details and top-level output may repeat successful step data.
  for (const step of result.steps || []) scan(step.details, step.name)
  for (const source of [result, result.details]) {
    const candidates: CombatReport[] = []
    if (source?.combat?.performance) candidates.push({name:'本次战斗', combat:source.combat})
    for (const claim of source?.claims || []) if (claim.combat?.performance) candidates.push({name:claim.target_name || '本次战斗',combat:claim.combat})
    const counts = new Map(represented)
    for (const report of candidates) {
      const key = combatKey(report.combat), count = counts.get(key) || 0
      if (count) counts.set(key, count - 1)
      else add(report.combat, report.name)
    }
  }
  const emitted = new Map<number, any>()
  for (const report of result.combat_reports || []) emitted.set(report.event_id, report.combat)
  for (const event of events) if (event.details.combat_summary) emitted.set(event.id, event.details.combat_summary)
  const emittedCounts = new Map(represented)
  for (const combat of emitted.values()) {
    if (!combat?.performance) continue
    const key = combatKey(combat), count = emittedCounts.get(key) || 0
    if (count) emittedCounts.set(key, count - 1)
    else reports.push({ name: '战斗记录', combat })
  }
  return reports
}

export function runtimeMetrics(result: Record<string, any>, events: RunEvent[]): Record<string, any> | null {
  if (result.runtime_metrics) return result.runtime_metrics
  for (let index = events.length - 1; index >= 0; index--) {
    const details = events[index]!.details
    if (details.runtime_metrics) return details.runtime_metrics as Record<string, any>
  }
  const legacy = events.filter(event => event.message === '运行指标')
  return legacy.length ? {latest: Object.assign({}, ...legacy.map(event => event.details)), legacy: true} : null
}
