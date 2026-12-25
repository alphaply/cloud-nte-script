import type { UpdateStatus } from './api'

export const installModeLabels: Record<UpdateStatus['mode'], string> = {
  docker: 'Docker 容器',
  git: 'Git 源码',
  zip: '预构建包 (ZIP)',
}

export function formatAssetSize(bytes?: number | null): string {
  if (!bytes || bytes <= 0) return ''
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatPublishedAt(iso?: string | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

export function canTriggerInAppApply(status?: UpdateStatus | null): boolean {
  if (!status || !status.has_update) return false
  if (status.mode === 'docker') return false
  return Boolean(status.can_apply)
}

export function summarizeReleaseNotes(notes?: string | null, maxLines = 12): string {
  const cleaned = (notes || '').trim()
  if (!cleaned) return '暂无更新说明，点击更新可获取最新版本修复与优化。'
  const lines = cleaned.split(/\r?\n/)
  if (lines.length <= maxLines) return cleaned
  return `${lines.slice(0, maxLines).join('\n')}\n…`
}
