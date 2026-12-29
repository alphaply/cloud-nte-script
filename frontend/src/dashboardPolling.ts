// Times are monotonic milliseconds. Mutations and returning to a visible tab always refresh.
export type UpdatedAt = Partial<Record<'active' | 'accounts' | 'schedules' | 'diagnostics' | 'history', number>>
export function engineStatus(diagnostics: {
  scheduler_enabled?: boolean; scheduler_running?: boolean; scheduler_lag_seconds?: number | null
} | null, disconnected: boolean) {
  if (disconnected) return '执行状态读取失败'
  if (!diagnostics) return '正在检查执行引擎'
  if (diagnostics.scheduler_enabled === false) return '任务调度已关闭'
  if (diagnostics.scheduler_running === false) return '任务调度未启动'
  if ((diagnostics.scheduler_lag_seconds ?? 0) > 10) return '任务调度延迟'
  return '执行引擎在线'
}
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
