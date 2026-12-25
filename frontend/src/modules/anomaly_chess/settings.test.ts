import { describe, it, expect, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import Editor from './AnomalyChessConfigEditor.vue'
import { fixedRuns } from './settings'

// Naive UI's popovers require a browser document. Render the editor around
// plain controls so SSR exercises the actual mode conditions and labels.
vi.mock('naive-ui', () => ({ NSelect: 'select', NInputNumber: 'input', NCheckbox: 'label' }))

describe('异象竞逐运行目标', () => {
  it('新建清单默认收集 4,200 张卡牌，隐藏固定局数输入', async () => {
    const html = await renderToString(h(Editor, { modelValue: { mode: 'regular' } }))
    expect(html).toContain('只用活动卡牌兑换')
    expect(html).not.toContain('对局数（1–20 局）')
  })
  it('固定刷局不受卡牌进度和旧的自动领取设置影响', async () => {
    const html = await renderToString(h(Editor, {
      modelValue: { run_mode: 'fixed_runs', claim_rewards: true, max_matches: 10 },
    }))
    expect(html).toContain('不兑换任何商品')
    expect(html).toContain('对局数（1–20 局）')
    expect(fixedRuns({ claim_rewards: false })).toBe(true)
  })
})
