import { afterEach, describe, expect, it, vi } from 'vitest'

class LocalSocket {
  static OPEN = 1
  static current: LocalSocket
  readyState = 1
  send = vi.fn()
  onmessage?: (event: {data:string}) => void
  onclose?: () => void
  constructor() { LocalSocket.current = this }
  receive(data: object) { this.onmessage?.({ data: JSON.stringify(data) }) }
  close() { this.readyState = 3; this.onclose?.() }
}

async function open(path: string) {
  vi.stubGlobal('location', new URL('http://127.0.0.1:9876/' + path + '/token/'))
  vi.stubGlobal('window', globalThis)
  vi.stubGlobal('WebSocket', LocalSocket)
  const client = await import('./wsClient')
  vi.stubGlobal('document', { hasFocus: () => true })
  const cleanup = client.connect()
  const ws = LocalSocket.current
  ws.receive({ type: 'hello', client_id: 'here', state: { ready: true, state: 'WATCH_IDLE' } })
  return { client, cleanup, ws }
}

afterEach(() => { vi.unstubAllGlobals(); vi.resetModules() })

describe('诊断台控制权', () => {
  it('增量合并审批状态，重连和清空时移除旧会话', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      const card = { id: 1, kind: 'approval_request', pending_approval: true }
      ws.receive({ type: 'agent_messages', messages: [card] })
      ws.receive({ type: 'agent_messages', messages: [{ ...card, pending_approval: false }, { id: 2 }] })
      expect(client.session.messages.map(m => m.id)).toEqual([1, 2])
      expect(client.session.messages[0].pending_approval).toBe(false)
      ws.receive({ type: 'agent_messages', messages: [{ id: 3 }], first_id: 2, goal: '持续探索' })
      expect(client.session.messages.map(m => m.id)).toEqual([2, 3])
      expect(client.session.goal).toBe('持续探索')
      ws.receive({ type: 'agent_messages', messages: [{ id: 3 }], reset: true })
      expect(client.session.messages.map(m => m.id)).toEqual([3])
      ws.receive({ type: 'hello', state: { ready: true } })
      expect(client.session.messages).toHaveLength(0)
    } finally { cleanup() }
  })
  it('空闲发送目标，运行中发送纠偏，手动继续仅传补充说明', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      for (const type of ['agent_chat', 'agent_steer', 'agent_resume']) {
        ws.receive({ type: 'state', state: { agent: { running: type === 'agent_steer' } } })
        const result = client.sendGoal(' 核对 ', 'step', 3, type === 'agent_resume')
        const { rid, ...event } = JSON.parse(ws.send.mock.calls.at(-1)![0])
        expect(event).toEqual({ type, text: '核对', ...(type === 'agent_chat' && { mode: 'step', max_steps: 3, use_som: false, compact_vision: false }) })
        ws.receive({ type: 'reply', rid, ok: true, result: true })
        expect(await result).toBe(true)
      }
    } finally { cleanup() }
  })
  it('持续执行与省流只用于新目标', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      const result = client.sendGoal('探索', 'auto_play', null, false, false, true)
      const { rid, ...event } = JSON.parse(ws.send.mock.calls.at(-1)![0])
      ws.receive({ type: 'reply', rid, ok: true, result: true })
      expect(await result).toBe(true)
      expect(event).toEqual({ type: 'agent_chat', text: '探索', mode: 'auto_play', max_steps: null, use_som: false, compact_vision: true })
    } finally { cleanup() }
  })
  it('新目标携带工具和发图设置，增量回执只保留最近十二张预览', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      const settings = { tool_mode: 'concise' as const, visual_window: 6, allow_combat: true }
      const result = client.sendGoal('探索', 'auto_play', 8, false, false, false, settings)
      const event = JSON.parse(ws.send.mock.calls[0][0])
      expect(event).toMatchObject(settings)
      ws.receive({ type: 'reply', rid: event.rid, ok: true, result: true })
      await result
      for (let id = 1; id <= 15; id++) {
        ws.receive({ type: 'agent_messages', messages: [{ id, thumbnail: '/9j/AA==' }] })
      }
      expect(client.session.messages.filter(m => m.thumbnail)).toHaveLength(12)
      expect(client.session.messages[2].thumbnail).toBeUndefined()
      expect(client.session.messages[3].thumbnail).toBe('/9j/AA==')
      ws.receive({ type: 'agent_messages', messages: [{ id: 16, thumbnail: 'https://invalid' }] })
      expect(client.session.messages.at(-1)?.thumbnail).toBeUndefined()
    } finally { cleanup() }
  })
  it('旁观页面即使调用控制方法也不发送操作', async () => {
    const { client, cleanup, ws } = await open('ro')
    try {
      expect(client.readonly).toBe(true)
      expect(client.endpoint('frames').href).toBe('ws://127.0.0.1:9876/ro/token/frames')
      await expect(client.request('key_down')).rejects.toThrow('无操控连接')
      await expect(client.sendGoal('移动', 'auto_play', 2)).rejects.toThrow('无操控连接')
      ws.receive({ type: 'agent_messages', messages: [{ id: 1, text: '私有' }] })
      expect(client.session.messages).toHaveLength(0)
      client.release(true)
      expect(ws.send).not.toHaveBeenCalled()
    } finally { cleanup() }
  })
  it('必须先得到本页的接管回执；状态广播不能授予控制，断开立即清除', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      expect(client.mine.value).toBe(false)
      expect(ws.send).not.toHaveBeenCalled()
      const take = client.take()
      const req = JSON.parse(ws.send.mock.calls[0][0])
      expect(req.type).toBe('take')
      ws.receive({ type: 'state', state: { active: true, owner: 'here' } })
      expect(client.mine.value).toBe(false)
      ws.receive({ type: 'reply', rid: req.rid, ok: true, result: 15 })
      await take
      expect(client.mine.value).toBe(true)
      ws.close()
      expect(client.mine.value).toBe(false)
      expect(client.session.lease).toBeNull()
    } finally { cleanup() }
  })
})
