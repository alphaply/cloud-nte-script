import type { Account } from './api'

export function accountDraft(account?: Account) {
  return {
    name: account?.name ?? '',
    note: account?.note ?? '',
    protagonist_name: account?.protagonist_name ?? '',
    login_phone: account?.login_phone ?? '',
    enabled: account?.enabled ?? true,
    redeem_play_card: account ? account.redeem_play_card === true : true,
  }
}
