import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { describe, expect, it } from 'vitest'

const ui = (name: string) => readFileSync(new URL(`../../desktop/ui/${name}`, import.meta.url), 'utf8')

function splash() {
  const elements = new Map<string, Record<string, unknown>>()
  const get = (id: string) => {
    if (!elements.has(id)) elements.set(id, {})
    return elements.get(id)!
  }
  let now = 0
  const render = runInNewContext(ui('app.js') + '\nrender', {
    document: {
      getElementById: get, querySelector: get, querySelectorAll: () => [],
      body: { classList: { toggle() {} } },
    },
    window: { __TAURI__: { core: { invoke: () => new Promise(() => {}) } } },
    performance: { now: () => now },
  })
  return { render, get, advance: (ms: number) => { now += ms } }
}

describe('desktop startup', () => {
  it('keeps the live row outside collapsed details and handles missing totals', () => {
    const html = ui('index.html')
    expect(html).toMatch(/<progress[^>]*><\/progress>\s*<div id="transfer"/)
    expect(html).toContain('<details>')
    expect(html.indexOf('id="transfer"')).toBeLessThan(html.indexOf('<details>'))
    const { get, render, advance } = splash()
    const transfer = {
      received: 14_200_000, total: 32_800_000, bytes_per_second: 2_400_000,
      source: '加速源', index: 1, count: 5,
    }
    render({ percent: 42, transfer })
    expect(get('transfer').textContent).toBe('14.2 / 32.8 MB · 2.4 MB/s · 加速源 1/5')
    const unknown = { ...transfer, total: 0, bytes_per_second: 48_500 }
    render({ percent: 43, transfer: unknown })
    expect(get('transfer').textContent).toBe('14.2 MB · 48.5 KB/s · 加速源 1/5')
    advance(2400)
    render({ percent: 43, transfer: unknown })
    expect(get('transfer').textContent).toContain('0 B/s')
  })

  it('shows retries and elapsed time while keeping the bar monotonic across phases', () => {
    const { get, render, advance } = splash()
    render({ percent: 50, phase: 'updating' })
    render({ percent: 31, phase: 'updating', transfer: {
      received: 0, index: 2, count: 4, source: '直连源', retry: true, reason: '速度过低',
    } })
    expect(get('bar').value).toBe(50)
    expect(get('transfer').textContent).toContain('直连源 2/4 · 速度过低，换源重试')
    render({ percent: 26, transfer: { source: '阿里镜像', elapsed: 6 } })
    expect(get('transfer').textContent).toBe('阿里镜像 · 已用时 6s')
    expect(get('percent').textContent).toBe('50%')
    render({ percent: 63, message: '旧版进度' })
    advance(3300)
    render({ percent: 63, message: '旧版进度' })
    expect(get('transfer').textContent).toBe('已用时 3s')
    render({ failed: true })
    expect(get('transfer').hidden).toBe(true)
    render({ percent: 4 })
    expect(get('bar').value).toBe(4)
    render({ percent: 100, phase: 'ready' })
    render({ percent: 15, phase: 'updating' })
    expect(get('bar').value).toBe(15)
  })
})
