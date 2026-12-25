import { describe, expect, it } from 'vitest'
import { formatElapsed, FRAME_STALE_MS, isKeepaliveMessage, isStreamStale } from './frameHealth'

describe('静态画面心跳与断流判定', () => {
  it('只把合法 keepalive JSON 文本识别为存活心跳', () => {
    expect(isKeepaliveMessage('{"type":"keepalive","static":true}')).toBe(true)
    expect(isKeepaliveMessage('{"type":"other"}')).toBe(false)
    expect(isKeepaliveMessage('{"type":"keepalive"}')).toBe(false)
    expect(isKeepaliveMessage('{"type":"keepalive","static":false}')).toBe(false)
    expect(isKeepaliveMessage('{"type":"keepalive","static":"true"}')).toBe(false)
    expect(isKeepaliveMessage('not-json')).toBe(false)
    expect(isKeepaliveMessage(new Blob(['x']))).toBe(false)
  })

  it('首帧前不误报断流；静态心跳刷新后保持在线；超过阈值判为断流', () => {
    expect(isStreamStale(0, 10_000)).toBe(false)
    const frameAt = 1_000
    expect(isStreamStale(frameAt, frameAt + FRAME_STALE_MS)).toBe(false)
    // Simulates static keepalive refreshing lastAliveAt
    const refreshedAt = frameAt + 1_000
    expect(isStreamStale(refreshedAt, refreshedAt + 1_200)).toBe(false)
    // Real backend stall / missing video stops keepalives
    expect(isStreamStale(refreshedAt, refreshedAt + FRAME_STALE_MS + 1)).toBe(true)
  })

  it('格式化录制计时与会话倒计时', () => {
    expect(formatElapsed(0)).toBe('00:00')
    expect(formatElapsed(65)).toBe('01:05')
    expect(formatElapsed(3661)).toBe('1:01:01')
    expect(formatElapsed(-5)).toBe('00:00')
  })
})
