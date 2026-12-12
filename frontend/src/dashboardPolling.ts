// Times are monotonic milliseconds. Mutations and returning to a visible tab always refresh.
export type UpdatedAt = Partial<Record<'active' | 'accounts' | 'schedules' | 'diagnostics' | 'history', number>>
export function pollDue(now: number, last: UpdatedAt, live: boolean, hidden: boolean) {
  if (live || last.active === undefined) return true
  return now - last.active >= (hidden ? 30000 : 5000) - 150
}

export function dashboardReads(view: string, now: number, last: UpdatedAt, live: boolean, force: boolean) {
  const due = (name: keyof UpdatedAt, interval: number) => force || now - (last[name] ?? -Infinity) >= interval - 150
  const schedulePage = view === 'overview' || view === 'schedules'
  return {
    accounts: live || due('accounts', 15000),
    schedules: force || (schedulePage && due('schedules', 15000)),
    diagnostics: live || view === 'system' || due('diagnostics', 60000),
    queue: force || live || view === 'queue',
    history: (view === 'accounts' || view === 'overview') && due('history', 30000),
  }
}
