export const FRAME_STALE_MS = 1800

export function isKeepaliveMessage(data: unknown): boolean {
  if (typeof data !== 'string') return false
  try {
    const parsed = JSON.parse(data)
    return parsed?.type === 'keepalive' && parsed.static === true
  } catch {
    return false
  }
}

export function isStreamStale(lastAliveAt: number, now: number, timeoutMs = FRAME_STALE_MS): boolean {
  return lastAliveAt > 0 && now - lastAliveAt > timeoutMs
}

export function formatElapsed(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds))
  const h = Math.floor(safe / 3600)
  const m = Math.floor((safe % 3600) / 60)
  const s = safe % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return (h > 0 ? `${h}:` : '') + `${pad(m)}:${pad(s)}`
}
