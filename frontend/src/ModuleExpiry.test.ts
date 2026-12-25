import { afterEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { ref } from 'vue'
import ModuleExpiry from './ModuleExpiry.vue'
import { watchModuleExpiry } from './moduleExpiry'

const expiresAt = '2027-01-28T05:59:59+08:00'
const module = { kind: 'test', name: '活动', fields: [], expires_at: expiresAt }
afterEach(() => { vi.useRealTimers() })

it('shows the server date before expiry even when the UTC date differs', async () => {
  vi.useFakeTimers().setSystemTime(Date.parse(expiresAt) - 1)
  expect(await renderToString(h(ModuleExpiry, { module }))).toContain('限时至 1月28日')
})
it('shows the automatic skip at the deadline', async () => {
  vi.useFakeTimers().setSystemTime(Date.parse(expiresAt))
  expect(await renderToString(h(ModuleExpiry, { module }))).toContain('活动已结束 · 1月28日截止 · 自动跳过')
})
it('hides the badge for permanent activities', async () => {
  expect(await renderToString(h(ModuleExpiry, {}))).not.toContain('<time')
})

it('disables manual runs and scheduling while a catalog stays open', () => {
  vi.useFakeTimers().setSystemTime(Date.parse(expiresAt) - 1000)
  const catalog = ref({ modules: [{ ...module, available: true }] })
  const stop = watchModuleExpiry(catalog)
  expect(catalog.value.modules[0]?.available).toBe(true)
  vi.advanceTimersByTime(1000)
  expect(catalog.value.modules[0]?.available).toBe(false)
  stop()
})
