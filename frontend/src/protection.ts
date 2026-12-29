import type { ModuleInstance, Plan } from './plans'

export const defaultTimeoutMinutes = 120

export function setProtectionMinutes(
  plan: Pick<Plan, 'inherit_timeout' | 'timeout_seconds'>,
  minutes: number | null,
  inheritedMinutes = defaultTimeoutMinutes,
) {
  plan.inherit_timeout = minutes === null
  plan.timeout_seconds = (minutes ?? inheritedMinutes) * 60
}

type Item = Pick<ModuleInstance, 'kind' | 'params' | 'enabled'>

function targetMinutes({ kind, params, enabled }: Item): number {
  if (!enabled) return 0
  if (kind === 'auction' && params.auction?.run_by === 'time')
    return params.auction.minutes ?? 0
  const volleyball = params.volleyball
  if (kind === 'volleyball' && volleyball?.mode === 'challenge' && volleyball.limit === 'minutes')
    return volleyball.minutes ?? 0
  return 0
}

export function protectionHint(modules: Item[], timeoutSeconds = defaultTimeoutMinutes * 60, standalone = false) {
  const minutes = modules.reduce((total, item) => total + targetMinutes(item), 0)
  if (!minutes) return ''
  const configured = Math.ceil(timeoutSeconds / 60)
  const prefix = standalone ? '单独运行时，' : '本次'
  return minutes + 30 > configured
    ? `${prefix}保护上限自动放宽至 ${minutes + 30} 分钟（挂机 ${minutes} 分钟，另留 30 分钟）。`
    : `${prefix}保护上限为 ${configured} 分钟。`
}
