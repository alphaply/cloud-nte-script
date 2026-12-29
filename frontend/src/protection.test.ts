import { expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import AuctionSettings from './AuctionSettings.vue'
import { newAuctionSettings } from './auction'
import { protectionHint, setProtectionMinutes } from './protection'

vi.mock('naive-ui', () => ({
  NSelect: () => null, NInputNumber: () => null, NCheckbox: () => null,
  NRadioButton: () => null, NRadioGroup: () => null,
}))

const timed = (minutes: number) => ({
  kind: 'auction', enabled: true, params: { auction: { run_by: 'time', minutes } },
})

it('uses one buffer for all enabled time goals and keeps longer user limits', () => {
  const volleyball = { kind: 'volleyball', enabled: true,
    params: { volleyball: { mode: 'challenge', limit: 'minutes', minutes: 60 } } }
  expect(protectionHint([timed(90)])).toBe('本次保护上限为 120 分钟。')
  expect(protectionHint([timed(30)], 65 * 60)).toContain('65 分钟')
  expect(protectionHint([timed(60), volleyball, { ...timed(500), enabled: false }]))
    .toContain('自动放宽至 150 分钟')
  expect(protectionHint([{ ...volleyball, params: { volleyball: { ...volleyball.params.volleyball, mode: 'weekly' } } }])).toBe('')
  expect(protectionHint([{ ...timed(120), params: { auction: { run_by: 'matches', minutes: 120 } } }])).toBe('')
})

it('restores the account limit after clearing a plan or slot override', () => {
  const slot = { inherit_timeout: true, timeout_seconds: 65 * 60 }
  setProtectionMinutes(slot, 180, 65)
  expect(slot).toEqual({ inherit_timeout: false, timeout_seconds: 180 * 60 })
  setProtectionMinutes(slot, null, 65)
  expect(slot).toEqual({ inherit_timeout: true, timeout_seconds: 65 * 60 })
  expect(protectionHint([timed(60)], slot.timeout_seconds)).toContain('自动放宽至 90 分钟')
  setProtectionMinutes(slot, null)
  expect(slot.timeout_seconds).toBe(120 * 60)
})

it('distinguishes a standalone estimate from a run and excludes disabled goals', () => {
  expect(protectionHint([timed(480)], 7200, true)).toContain('单独运行时，保护上限自动放宽至 510 分钟')
  expect(protectionHint([{ ...timed(480), enabled: false }])).toBe('')
})

it('shows the effective overnight limit beside the auction time input', async () => {
  const modelValue = { ...newAuctionSettings(), mode: 'dividend' as const, run_by: 'time' as const, minutes: 480 }
  const html = await renderToString(h(AuctionSettings, {
    modelValue, protection: protectionHint([timed(480)]),
  }))
  expect(html).toContain('自动放宽至 510 分钟')
})
