import type { ModuleInstance } from './plans'

export const defaultTimeoutMinutes = 120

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

export function protectionHint(modules: Item[], timeoutSeconds = defaultTimeoutMinutes * 60) {
  const minutes = modules.reduce((total, item) => total + targetMinutes(item), 0)
  if (!minutes) return ''
  const configured = Math.ceil(timeoutSeconds / 60)
  return minutes + 30 > configured
    ? `本次保护上限自动放宽至 ${minutes + 30} 分钟（挂机 ${minutes} 分钟，另留 30 分钟）。`
    : `本次保护上限为 ${configured} 分钟。`
}
