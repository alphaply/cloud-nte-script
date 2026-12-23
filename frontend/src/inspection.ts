import type { Account } from './api'

export type InspectionStatus = {
  phase: 'idle'|'starting'|'connecting'|'ready'|'stopping'|'failed'
  id?: string
  account_id?: string
  started_at?: number
  expires_at?: number | null
  console_url?: string
  message?: string
}

export const inspectionLabels = {
  starting: '正在启动诊断', connecting: '正在连接云游戏', ready: '诊断中',
  stopping: '正在退出诊断', idle: '空闲', failed: '启动失败',
}

export function samePlayer(account: Account, other?: Account) {
  return other && (account.id === other.id || Boolean(account.expected_uid && account.expected_uid === other.expected_uid))
}

export function consolePath(status: InspectionStatus) {
  const path = status.console_url
  return path && ['ready', 'connecting'].includes(status.phase) && /^\/c\/[A-Za-z0-9_-]+\/$/.test(path) ? path : ''
}
