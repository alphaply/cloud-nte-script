export type PatrolMode = 'v1' | 'v2'
export type MaterialCounts = Record<string, number>
export type PatrolRound = {
  visited: number | null
  total: number | null
  last_stop: string | null
  finished: string | null
}
export type PatrolSummary = {
  completed: number
  materials: MaterialCounts
  unread: number
  audited_rows: number
  rounds?: PatrolRound[]
}
export type PatrolDay = {
  game_date: string
  material_drops?: MaterialCounts
  patrols?: Partial<Record<PatrolMode, PatrolSummary>>
}

export function materialRows(days: PatrolDay[], date: string, mode: PatrolMode | 'all') {
  const week = new Map<string, number>()
  let selected: MaterialCounts = {}
  for (const day of days) {
    const counts = mode === 'all' ? day.material_drops : day.patrols?.[mode]?.materials
    if (!counts) continue
    if (day.game_date === date) selected = counts
    for (const [name, quantity] of Object.entries(counts)) {
      week.set(name, (week.get(name) ?? 0) + quantity)
    }
  }
  return Array.from(week, ([name, total]) => ({ name, total, day: selected[name] ?? null }))
    .sort((a, b) => (b.day ?? -1) - (a.day ?? -1) || b.total - a.total || a.name.localeCompare(b.name, 'zh-CN'))
}
