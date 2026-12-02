import type { Account } from './api'

type Balance = Account['cloud_balance']

export function cloudDuration(minutes?: number | null) {
  if (minutes == null) return '未知'
  return Math.floor(minutes / 60) + ' 小时 ' + minutes % 60 + ' 分钟'
}

export function passLabel(balance: Balance) {
  switch (balance?.membership_status) {
    case 'active':
      if (balance.membership_days == null) return '已开通'
      return balance.membership_days === 0 ? '今天到期' : balance.membership_days + ' 天后到期'
    case 'inactive': return '未开通'
    case 'expired': return '已到期'
    default: return '未知'
  }
}
