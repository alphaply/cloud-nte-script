import { afterEach, describe, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { timeLabel } from './api'
import StaminaBalance from './StaminaBalance.vue'
import { estimateStamina } from './staminaBalance'

const start = Date.parse('2026-12-25T08:10:02+08:00')
const minute = 60_000
const reading = {
  value: 30, capacity: 360, observed_at: start / 1000,
  recovery_seconds: 118_800, full_at: '2026-12-26T17:10:02+08:00',
}

describe('本性像素自然恢复', () => {
  it('从最近读取时刻起，每满一个恢复周期才增加一点', () => {
    expect(estimateStamina(reading, start)).toMatchObject({ current: 30, eta: '约 33 小时后满' })
    expect(estimateStamina(reading, start + 6 * minute - 1)?.current).toBe(30)
    expect(estimateStamina(reading, start + 6 * minute)?.current).toBe(31)
    expect(estimateStamina(reading, start + 518 * minute)).toMatchObject({
      current: 116, eta: '约 24 小时 22 分钟后满', value: 30,
    })
  })

  it('回满前不足一分钟向上取整，达到上限后停止增长', () => {
    const full = Date.parse(reading.full_at)
    expect(estimateStamina(reading, full - 1)).toMatchObject({ current: 359, eta: '约 1 分钟后满' })
    for (const now of [full, full + 24 * 60 * minute]) {
      expect(estimateStamina(reading, now)).toMatchObject({ current: 360, eta: '预计已满' })
    }
  })

  it.each([300, 405])('已满或溢出的读数 %i/300 不倒扣', value => {
    const full = { value, capacity: 300, observed_at: start / 1000, recovery_seconds: 0 }
    expect(estimateStamina(full, start + 120 * minute)).toMatchObject({ current: value, eta: '预计已满' })
  })

  it('按接口提供的恢复总时长和实际容量推算，零体力也有效', () => {
    const empty = { value: 0, capacity: 240, observed_at: start / 1000, recovery_seconds: 86_400 }
    expect(estimateStamina(empty, start + 120 * minute)).toMatchObject({
      current: 20, capacity: 240, eta: '约 22 小时后满',
    })
  })

  it('仅有秒级回满时间时仍保留采样的小数秒精度', () => {
    const sample = { ...reading, observed_at: start / 1000 + 0.5, recovery_seconds: undefined }
    expect(estimateStamina(sample, start + 6 * minute)?.current).toBe(30)
    expect(estimateStamina(sample, start + 6 * minute + 500)?.current).toBe(31)
  })

  it.each([undefined, null, NaN, Infinity, -1, 0, 'bad-date', start / 1000 + 1])(
    '采样时间 %s 无效或在未来时只保留读数', observed_at => {
      expect(estimateStamina({ ...reading, observed_at }, start)).toMatchObject({
        value: 30, current: null, eta: '暂无法估算',
      })
    },
  )

  it('缺少可靠恢复时间不做推算，缺少有效读数不显示余额', () => {
    const sample = { ...reading, full_at: 'bad-date', recovery_seconds: undefined }
    expect(estimateStamina(sample, start + minute)?.current).toBeNull()
    expect(estimateStamina({ ...sample, full_at: null }, start)?.current).toBeNull()
    expect(estimateStamina(null, start)).toBeNull()
    expect(estimateStamina({ ...reading, capacity: 0 }, start)).toBeNull()
    expect(estimateStamina({ ...reading, value: NaN }, start)).toBeNull()
  })
})

describe('体力卡片', () => {
  afterEach(() => { vi.useRealTimers() })

  it('进度条跟随预估值，副说明保留原始读数和采样时间', async () => {
    vi.useFakeTimers().setSystemTime(start + 15 * 60 * minute)
    const html = await renderToString(h(StaminaBalance, { reading }))
    expect(html).toContain('本性像素 约 180/360')
    expect(html).toContain('约 18 小时后满')
    expect(html).toContain('width:50%')
    expect(html).toContain('最近读取 30/360 · ' + timeLabel(reading.observed_at))
  })

  it('未采样和无法推算时不显示错误日期或虚构回满时间', async () => {
    expect(await renderToString(h(StaminaBalance))).toContain('本性像素 待读取')
    const html = await renderToString(h(StaminaBalance, { reading: { ...reading, observed_at: Infinity } }))
    expect(html).toContain('暂无法估算')
    expect(html).toContain('最近读取 30/360 · —')
    expect(html).not.toMatch(/Invalid Date|NaN|预计已满/)
  })
})
