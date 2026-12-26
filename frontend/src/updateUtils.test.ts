import { describe, expect, it } from 'vitest'
import type { UpdateStatus } from './api'
import {
  canTriggerInAppApply,
  formatAssetSize,
  installModeLabels,
  summarizeReleaseNotes,
} from './updateUtils'

const baseStatus: UpdateStatus = {
  current_version: '0.1.5.8',
  mode: 'zip',
  latest_version: '0.1.5.9',
  latest_tag: 'v0.1.5.9',
  has_update: true,
  release_notes: '- 修复自动更新',
  published_at: '2026-12-25T03:00:00Z',
  download_url: 'https://github.com/alphaply/cloud-nte-script/releases/download/v0.1.5.9/cloud-nte-script-v0.1.5.9-prebuilt.zip',
  asset_size: 4_500_000,
  last_checked_at: 1735095600,
  last_check_error: null,
  last_mirror_used: 'https://gh-proxy.org/',
  last_rollback: null,
  skipped_failed_versions: [],
  git_branch: null,
  workspace_clean: null,
  can_apply: true,
  cannot_apply_reason: null,
  docker_update_command: null,
  auto_update_on_start: true,
  update_mirror_url: '',
  docs_manifest_url: '',
  env_auto_update_override: null,
}

describe('updateUtils', () => {
  it('labels all three runtime modes', () => {
    expect(installModeLabels.docker).toBe('Docker 容器')
    expect(installModeLabels.git).toBe('Git 源码')
    expect(installModeLabels.zip).toBe('预构建包 (ZIP)')
  })

  it('formats asset sizes cleanly', () => {
    expect(formatAssetSize(null)).toBe('')
    expect(formatAssetSize(512 * 1024)).toBe('512 KB')
    expect(formatAssetSize(4_500_000)).toBe('4.3 MB')
  })

  it('allows apply only for non-docker updatable installations', () => {
    expect(canTriggerInAppApply(baseStatus)).toBe(true)
    expect(canTriggerInAppApply({ ...baseStatus, mode: 'docker', can_apply: false })).toBe(false)
    expect(canTriggerInAppApply({ ...baseStatus, mode: 'git', can_apply: false })).toBe(false)
    expect(canTriggerInAppApply({ ...baseStatus, has_update: false })).toBe(false)
  })

  it('truncates long release notes and handles empty notes', () => {
    expect(summarizeReleaseNotes('')).toContain('暂无更新说明')
    const many = Array.from({ length: 15 }, (_, i) => `- item ${i + 1}`).join('\n')
    const summary = summarizeReleaseNotes(many, 3)
    expect(summary.split('\n')).toHaveLength(4)
    expect(summary.endsWith('…')).toBe(true)
  })
})
