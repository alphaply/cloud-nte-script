import { describe, expect, it } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import CombatCatalogStatus from './CombatCatalogStatus.vue'
import type { Catalog, Pack } from './profileStrategies'

const pack = (...names: string[]) => ({ version: 'custom', profiles: names.map(character => ({ character })) } as Pack)
const remote: Catalog = {
  source: 'remote', version: 'abcdef123456',
  profiles: Array.from({ length: 27 }, (_, i) => ({ character: `角色${i + 1}`, role: i ? 'buffer' : 'sustain' })) as Catalog['profiles'],
}
const builtin: Catalog = { ...remote, source: 'builtin', profiles: remote.profiles.slice(0, 4) }
function render(catalog?: Catalog, inherited = false, overrides = pack(), error = '') {
  return renderToString(h(CombatCatalogStatus, { catalog, inherited, overrides, error }))
}

describe('已生效的角色档案与可选覆盖', () => {
  it('空覆盖仍突出显示同步版本、数量和原始 v2 定位', async () => {
    const html = await render(remote)
    expect(html).toContain('在线角色档案已自动生效 · 共 27 位角色（abcdef12）')
    expect(html).toContain('角色1 · 生存')
    expect(html).toContain('角色27 · 增益')
    expect(html).not.toContain('abcdef123456')
  })
  it('继承的目录与全局覆盖同时可见', async () => {
    expect(await render(remote, true)).toContain('已自动应用同步目录（27 位角色）')
    const html = await render(remote, true, pack('黑羽', '薄荷'))
    expect(html).toContain('全局覆盖：黑羽、薄荷')
    expect(html).not.toContain('使用内置策略')
  })
  it('固定出招序列不会误报已自动排轴', async () => {
    const html = await renderToString(h(CombatCatalogStatus, { catalog: remote, overrides: pack(), sequence: true, error: '' }))
    expect(html).toContain('固定出招序列')
    expect(html).not.toContain('已自动生效')
  })
  it('只有确认使用内置档案且没有覆盖时才显示内置策略', async () => {
    expect(await render(builtin, true)).toContain('使用内置策略')
    expect(await render(builtin)).toContain('当前使用内置档案（4 位角色）')
    expect(await render(builtin, true, pack('黑羽'))).not.toContain('使用内置策略')
    expect(await render(undefined, true)).not.toContain('使用内置策略')
    expect(await render(undefined, true, pack(), '离线')).toContain('无法确认当前角色档案')
  })
})
