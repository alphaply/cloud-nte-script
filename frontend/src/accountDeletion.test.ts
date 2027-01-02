import type { DialogOptions } from 'naive-ui'
import { afterEach, expect, it, vi } from 'vitest'
import { confirmAccountDeletion } from './accountDeletion'

afterEach(() => vi.unstubAllGlobals())

function setup() {
  const account = { id: 'account-a', name: '周末账号' }
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const dialog = { warning: vi.fn((options: DialogOptions) => ({ ...options, key: 'test', destroy: vi.fn() })) }
  const message = { success: vi.fn(), warning: vi.fn(), error: vi.fn() }
  const refresh = vi.fn(async (_id: string) => {})
  confirmAccountDeletion(account, dialog, message, refresh)
  const prompt = dialog.warning.mock.results[0].value
  return { account, fetch, prompt, refresh, message }
}

it('二次确认前不发请求，确认后只删除弹窗指定的账号，退场时仍显示原名', async () => {
  const { account, fetch, prompt, refresh, message } = setup()
  expect(prompt.negativeText).toBe('取消')
  expect(prompt.positiveText).toBe('确认删除')
  expect(prompt.content).toContain('不影响游戏内数据')
  expect(fetch).not.toHaveBeenCalled()
  account.id = 'account-b'
  account.name = ''
  fetch.mockResolvedValue(Response.json({ ok: true }))
  const deleting = prompt.onPositiveClick()
  expect(prompt.closeOnEsc).toBe(false)
  expect(prompt.negativeButtonProps?.disabled).toBe(true)
  await Promise.all([deleting, prompt.onPositiveClick()])
  expect(fetch).toHaveBeenCalledOnce()
  expect(fetch).toHaveBeenCalledWith('/api/v1/accounts/account-a', expect.objectContaining({ method: 'DELETE' }))
  expect(refresh).toHaveBeenCalledExactlyOnceWith('account-a')
  expect(message.success).toHaveBeenCalledWith('已删除「周末账号」')
  expect(prompt.content).toContain('「周末账号」')
  expect(prompt.content).not.toContain('undefined')
})

it('账号忙时显示服务端原因，保留页面并允许取消', async () => {
  const { fetch, prompt, refresh, message } = setup()
  const detail = '请先停止或取消该账号的任务后再删除'
  fetch.mockResolvedValue(Response.json({ detail }, { status: 409 }))
  expect(await prompt.onPositiveClick()).toBe(false)
  expect(prompt.loading).toBe(false)
  expect(prompt.closeOnEsc).toBe(true)
  expect(prompt.negativeButtonProps?.disabled).toBe(false)
  expect(message.error).toHaveBeenCalledWith(detail)
  expect(refresh).not.toHaveBeenCalled()
  expect(message.success).not.toHaveBeenCalled()
})

it('已删除时提示清理警告，刷新失败也不重新提交', async () => {
  const { fetch, prompt, refresh, message } = setup()
  fetch.mockResolvedValue(Response.json({ ok: true, warning: '部分文件仍被占用' }))
  refresh.mockRejectedValue(new Error('读取超时'))
  await prompt.onPositiveClick()
  expect(message.warning).toHaveBeenCalledWith('部分文件仍被占用')
  expect(message.warning).toHaveBeenCalledWith(expect.stringContaining('列表刷新失败'))
  expect(fetch).toHaveBeenCalledOnce()
})
