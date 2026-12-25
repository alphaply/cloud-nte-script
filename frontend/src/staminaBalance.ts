import type { InjectionKey } from 'vue'
import type { Account } from './api'

type Reading = Account['stamina']

// The nested plan editors only have an account ID. Use the same live reading
// as the dashboard, independently of the snapshot used for the plan budget.
export const staminaForAccount: InjectionKey<(id: string) => Reading> = Symbol('staminaForAccount')

function timeToFull(remainingMs: number) {
  if (remainingMs <= 0) return '预计已满'
  const minutes = Math.ceil(remainingMs / 60_000)
  const parts = []
  if (minutes >= 60) parts.push(Math.floor(minutes / 60) + ' 小时')
  if (minutes % 60) parts.push(minutes % 60 + ' 分钟')
  return '约 ' + parts.join(' ') + '后满'
}

export function estimateStamina(reading: Reading, nowMs: number) {
  if (!reading) return null
  const { value, capacity, observed_at, recovery_seconds, full_at } = reading
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0 ||
      typeof capacity !== 'number' || !Number.isSafeInteger(capacity) || capacity <= 0) return null

  const observedAt = typeof observed_at === 'number' && observed_at > 0 &&
    Number.isFinite(new Date(observed_at * 1000).getTime()) ? observed_at : null
  const sample = { value, capacity, observedAt }
  const unavailable = { ...sample, current: null, eta: '暂无法估算' }
  if (observedAt == null || !Number.isFinite(nowMs) || nowMs < observedAt * 1000) return unavailable
  const missing = capacity - value
  if (missing <= 0) return { ...sample, current: value, eta: '预计已满' }

  // core/stamina.py returns missing * STAMINA_REGEN_SECONDS. full_at is
  // serialized to whole seconds, while observed_at keeps its fraction.
  const recoveryMs = typeof recovery_seconds === 'number' && recovery_seconds > 0
    ? recovery_seconds * 1000
    : Date.parse(typeof full_at === 'string' ? full_at : '') - Math.floor(observedAt) * 1000
  if (!Number.isFinite(recoveryMs) || recoveryMs <= 0) return unavailable
  const elapsedMs = nowMs - observedAt * 1000
  const restored = Math.floor(elapsedMs / (recoveryMs / missing))
  return {
    ...sample,
    current: Math.min(capacity, value + restored),
    eta: timeToFull(recoveryMs - elapsedMs),
  }
}
