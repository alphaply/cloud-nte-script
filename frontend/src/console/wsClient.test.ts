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
  it('旁观页面即使调用控制方法也不发送操作', async () => {
    const { client, cleanup, ws } = await open('ro')
    try {
      expect(client.readonly).toBe(true)
      expect(client.endpoint('frames').href).toBe('ws://127.0.0.1:9876/ro/token/frames')
      await expect(client.request('key_down')).rejects.toThrow('无操控连接')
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
