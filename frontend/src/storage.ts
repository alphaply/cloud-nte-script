import type { components } from './generated/api'

export type StorageReport = components['schemas']['StorageReport']
export type StoragePreview = components['schemas']['Preview']
export type CleanupResult = components['schemas']['CleanupResult']
export type Category = StoragePreview['categories'][number]

export const categories: Category[] = ['diagnostics', 'history', 'downloads']
export const headings: Record<Category, string> = {
  diagnostics: '诊断截图、日志与录像',
  history: '历史运行记录',
  downloads: '下载与依赖缓存',
}

export function bytes(value: number) {
  if (!Number.isFinite(value) || value < 1) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  const i = Math.min(units.length - 1, Math.floor(Math.log2(value) / 10))
  return Number((value / 1024 ** i).toFixed(1)) + ' ' + units[i]
}

export function canClear(report: StorageReport, key: Category) {
  const item = report[key]
  return (item.count > 0 || item.reclaimable_bytes > 0) && (key !== 'downloads' || report.managed)
}

export function defaults(report: StorageReport) {
  return categories.filter(key => key !== 'history' && canClear(report, key))
}

export function estimated(report: StorageReport, keys: Category[]) {
  return keys.reduce((sum, key) => sum + report[key].reclaimable_bytes, 0)
}

export function total(report: StorageReport) {
  return categories.reduce((sum, key) => sum + report[key].size_bytes, report.protected.size_bytes)
}
