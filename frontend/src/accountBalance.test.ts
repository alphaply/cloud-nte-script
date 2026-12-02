import { describe, expect, it } from 'vitest'
import { cloudDuration, passLabel } from './accountBalance'

describe('账户卡片的官网读数', () => {
  it('保留零值与两种官方时长格式', () => {
    expect([505, 152, 0, null, undefined].map(cloudDuration)).toEqual([
      '8 小时 25 分钟', '2 小时 32 分钟', '0 小时 0 分钟', '未知', '未知',
    ])
  })
  it('按可用精度展示畅玩卡', () => {
    const active = { checked_at: 1, membership_status: 'active' as const }
    expect(passLabel({ ...active, membership_days: 6 })).toBe('6 天后到期')
    expect(passLabel({ ...active, membership_days: 0 })).toBe('今天到期')
    expect(passLabel(active)).toBe('已开通')
    expect(passLabel({ ...active, membership_status: 'inactive' })).toBe('未开通')
    expect(passLabel({ ...active, membership_status: 'expired' })).toBe('已到期')
    expect(passLabel(undefined)).toBe('未知')
  })
})
