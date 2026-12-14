import type { RunEvent } from './api'

export function giftReceipts(items: {character:string; count:number; verified?:boolean}[] = []) {
  const totals = new Map<string,number>()
  for (const item of items) {
    if (!item.verified || !item.character || !Number.isInteger(item.count) || item.count <= 0) continue
    totals.set(item.character, (totals.get(item.character) || 0) + item.count)
  }
  return Array.from(totals, ([character,count]) => ({character,count}))
}

export function isBlankEvent(event: RunEvent): boolean {
  return !(event.message || '').trim() && !Object.keys(event.details || {}).length
}

function drivingSample(event: RunEvent): boolean {
  return /^(?:营内 \d+\.\d+|公路直行|帐篷西侧向北|上坡|门前)，车位 /.test(event.message)
    || /^营内停车地图复核 |^放大地图视野已稳定，已重新读取车位和车头$/.test(event.message)
    || /^靠车已执行 [WASD] |^移动后车框横移 |^画面已确认镜头移动，路景横移 |^镜头输入已发送，目标向/.test(event.message)
}

export function eventHeadline(event: RunEvent): string {
  const leg = /^巡场 (\d+\/\d+) 已到(.+?)，用时 ([\d.]+) 秒，驾驶操作 \d+ 次，途中大地图复核 \d+ 次$/.exec(event.message)
  return leg ? `巡场 ${leg[1]} · ${leg[2]} · ${leg[3]} 秒` : event.message
}

export function coordinatePair(value: unknown): string | null {
  if (!Array.isArray(value) || value.length !== 2 || !value.every(n => typeof n === 'number' && Number.isFinite(n))) return null
  return `(${value[0].toFixed(3)}, ${value[1].toFixed(3)})`
}

export function eventContext(event: RunEvent): string {
  const d = event.details?.details as Record<string, unknown> | undefined
  if (!d) return ''
  if (typeof d.leg_index !== 'number') {
    if (event.details.code === 'game_page_not_recognized' && typeof d.expected_text === 'string') {
      return `待确认「${d.expected_text}」`
    }
    return ''
  }
  const point = typeof d.waypoint_index === 'number' ? `第 ${d.waypoint_index} 个路点` : ''
  const position = coordinatePair(d.position)
  return [`第 ${d.leg_index} 段`, point, position && `车位 ${position}`].filter(Boolean).join(' · ')
}

export function diagnosticEvent(event: RunEvent): boolean {
  if (['error', 'warning'].includes(event.level)) return false
  return event.level === 'debug' || event.message === '运行指标' ||
    !!event.details.runtime_metrics || !!event.details.combat_event ||
    event.message.startsWith('排轴输入：') || drivingSample(event)
}

// Keep every milestone and battle summary; cap only verbose samples in memory.
export function mergeRunEvents(current: RunEvent[], incoming: RunEvent[]): RunEvent[] {
  const byId = new Map(current.filter(e => !isBlankEvent(e)).map(event => [event.id, event]))
  for (const event of incoming) {
    if (!isBlankEvent(event)) byId.set(event.id, event)
  }
  const ordered = [...byId.values()].sort((a, b) => a.id - b.id)
  let diagnostics = 0
  return ordered.reverse().filter(event => !diagnosticEvent(event) || drivingSample(event) || ++diagnostics <= 200).reverse()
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
