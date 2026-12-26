import { describe, expect, it } from 'vitest'
import { bytes, canClear, defaults, estimated, total, type StorageReport } from './storage'

const report: StorageReport = {
  managed: true, busy_reason: null,
  diagnostics: { count: 2, size_bytes: 1024, reclaimable_bytes: 1024 },
  history: { count: 1, size_bytes: 256, reclaimable_bytes: 256 },
  downloads: { count: 4, size_bytes: 2048, reclaimable_bytes: 512 },
  protected: { count: 0, size_bytes: 4096, reclaimable_bytes: 0 },
}

describe('storage selection', () => {
  it('leaves history off and never includes protected data in the estimate', () => {
    expect(defaults(report)).toEqual(['diagnostics', 'downloads'])
    expect(estimated(report, defaults(report))).toBe(1536)
    expect(total(report)).toBe(7424)
  })
  it('respects unmanaged installs, empty groups and history with no net saving', () => {
    expect(defaults({ ...report, managed: false })).toEqual(['diagnostics'])
    expect(canClear({ ...report, history: { count: 1, size_bytes: 0, reclaimable_bytes: 0 } }, 'history')).toBe(true)
    expect(canClear({ ...report, diagnostics: report.protected }, 'diagnostics')).toBe(false)
  })
  it('keeps small and large values readable', () => {
    expect([0, 44, 1536, 2 ** 20, 3 * 2 ** 30, NaN].map(bytes))
      .toEqual(['0 B', '44 B', '1.5 KB', '1 MB', '3 GB', '0 B'])
  })
})
