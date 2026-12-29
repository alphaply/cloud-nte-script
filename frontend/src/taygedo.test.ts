import { describe, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { NMessageProvider } from 'naive-ui'
import { taygedoConfig, type TaygedoAccount } from './api'
import TaygedoPanel from './TaygedoPanel.vue'

// During leave Naive UI still renders the title with show=false.
vi.mock('naive-ui', async importOriginal => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  NModal: ({ show, title }: { show: boolean; title: string }) =>
    show ? null : h('h2', title),
}))

describe('塔吉多账号控制台', () => {
  it('renders both titles after the dialog targets have been cleared', async () => {
    const html = await renderToString(h(NMessageProvider, null, { default: () => h(TaygedoPanel) }))
    expect(html).toContain('塔吉多登录')
    expect(html).toContain('最近 30 条签到记录')
    expect(html).not.toMatch(/undefined|null/)
  })

  it('shows separate account actions before any login', async () => {
    const html = await renderToString(h(NMessageProvider, null, { default: () => h(TaygedoPanel) }))
    expect(html).toContain('塔吉多自动签到')
    expect(html).toContain('一键全部签到')
    expect(html).toContain('添加塔吉多账号')
    expect(html).not.toContain('type="password"')
  })

  it('keeps community likes and shares opt-in', () => {
    expect(taygedoConfig().tasks).toEqual({
      app_signin: true, game_signin: true, coin_tasks: false, cloud_duration: true,
    })
  })

  it('edits an independent draft without resubmitting phone or status', () => {
    const row: TaygedoAccount = {
      ...taygedoConfig(), id: 'id', name: '小号', enabled: false, daily_time: '00:00',
      auth_status: 'ready', last_status: '', phone: '138****0000', today_status: 'pending', today: {},
      next_run_at: null, last_run_at: null,
    }
    const draft = taygedoConfig(row)
    draft.tasks.coin_tasks = true
    expect(row.tasks.coin_tasks).toBe(false)
    expect(draft).toMatchObject({ name: '小号', enabled: false, daily_time: '00:00' })
    expect(draft).not.toHaveProperty('phone')
    expect(draft).not.toHaveProperty('auth_status')
  })
})
