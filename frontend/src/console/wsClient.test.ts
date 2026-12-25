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
  client.session.live = true
  return { client, cleanup, ws }
}

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.resetModules() })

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

  it('一键录制示范按序串联 take 与 demo_begin，支持停止保存与检查点', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      client.session.demoName = 'gate_demo'
      const beginTask = client.startDemoQuick()
      const takeReq = JSON.parse(ws.send.mock.calls[0][0])
      expect(takeReq.type).toBe('take')
      ws.receive({ type: 'reply', rid: takeReq.rid, ok: true, result: 7 })
      await new Promise(resolve => setTimeout(resolve, 0))
      const demoReq = JSON.parse(ws.send.mock.calls[1][0])
      expect(demoReq).toMatchObject({
        type: 'demo_begin',
        id: 7,
        name: 'gate_demo',
        capture_frames: true,
        sanitize: true,
      })
      ws.receive({ type: 'reply', rid: demoReq.rid, ok: true, result: { name: 'gate_demo' } })
      expect(await beginTask).toBe(true)

      ws.receive({ type: 'state', state: { ready: true, active: true, owner: 'here', recording: true, demo: true } })
      const cpTask = client.markDemoCheckpoint('门口')
      const cpReq = JSON.parse(ws.send.mock.calls[2][0])
      expect(cpReq).toMatchObject({ type: 'checkpoint', id: 7, label: '门口' })
      ws.receive({ type: 'reply', rid: cpReq.rid, ok: true, result: { frame: 'frames/0001_checkpoint.png' } })
      expect(await cpTask).toBeTruthy()

      const savedPayload = {
        sequence: { type: 'sequence', demo: true, steps: [] },
        python: '',
        macro: '/tmp/gate_demo.json',
        bundle: { name: 'gate_demo', status: 'saved', frames_saved: 4, trace_count: 2 },
      }
      const saveTask = client.saveDemoQuick()
      const saveReq = JSON.parse(ws.send.mock.calls[3][0])
      expect(saveReq).toMatchObject({ type: 'demo_save', id: 7, name: 'gate_demo' })
      ws.receive({ type: 'reply', rid: saveReq.rid, ok: true, result: savedPayload })
      expect(await saveTask).toEqual(savedPayload)
      expect(client.session.lastDemoResult?.bundle?.frames_saved).toBe(4)
      expect(client.session.lease).toBeNull()
      expect(JSON.parse(ws.send.mock.calls.at(-1)![0])).toMatchObject({ type: 'return', id: 7 })
    } finally { cleanup() }
  })

  it('take 失败时不发送 demo_begin，避免未获控制权误开录', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      const beginTask = client.startDemoQuick()
      const takeReq = JSON.parse(ws.send.mock.calls[0][0])
      ws.receive({ type: 'reply', rid: takeReq.rid, ok: true, result: null })
      expect(await beginTask).toBe(false)
      expect(ws.send).toHaveBeenCalledTimes(1)
    } finally { cleanup() }
  })

  it('无画面、别人接管、编辑器遮挡或非法名称均不打断当前操作', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      client.session.live = false
      await client.take()
      expect(await client.startDemoQuick()).toBe(false)
      client.session.live = true
      expect(await client.startDemoQuick({ name: '../demo' })).toBe(false)
      client.session.status.cloud_editor = 'filled'
      expect(await client.startDemoQuick()).toBe(false)
      ws.receive({ type: 'state', state: { ready: true, active: true, owner: 'elsewhere' } })
      expect(await client.startDemoQuick()).toBe(false)
      expect(ws.send).not.toHaveBeenCalled()
    } finally { cleanup() }
  })

  it.each([false, true])('急停或断流早于接管回执时退还迟到的租约，急停=%s', async emergency => {
    const { client, cleanup, ws } = await open('c')
    try {
      const starting = client.startDemoQuick()
      expect(await client.startDemoQuick()).toBe(false)
      await client.take()
      expect(ws.send).toHaveBeenCalledTimes(1)
      client.release(emergency)
      ws.receive({ type: 'reply', rid: 1, ok: true, result: 9 })
      expect(await starting).toBe(false)
      expect(JSON.parse(ws.send.mock.calls.at(-1)![0])).toMatchObject({ type: 'return', id: 9 })
      expect(ws.send.mock.calls.some(([data]) => JSON.parse(data).type === 'demo_begin')).toBe(false)
      expect(client.session).toMatchObject({ acquiring: false, recordingBusy: false, lease: null })
    } finally { cleanup() }
  })

  it.each([false, true])('开录报错或拒绝时只归还自动取得的租约，预先接管=%s', async manual => {
    const { client, cleanup, ws } = await open('c')
    try {
      if (manual) client.session.lease = 8
      const starting = client.startDemoQuick()
      if (!manual) {
        ws.receive({ type: 'reply', rid: 1, ok: true, result: 8 })
        await Promise.resolve()
        await Promise.resolve()
      }
      const begin = JSON.parse(ws.send.mock.calls.at(-1)![0])
      expect(begin).toMatchObject({ type: 'demo_begin', id: 8 })
      ws.receive({ type: 'reply', rid: begin.rid, ok: !manual, result: false, error: '写入失败' })
      expect(await starting).toBe(false)
      expect(client.session.lease).toBe(manual ? 8 : null)
      expect(client.session.recordingBusy).toBe(false)
      expect(client.session.error).toBe(true)
      expect(JSON.parse(ws.send.mock.calls.at(-1)![0]).type).toBe(manual ? 'demo_begin' : 'return')
    } finally { cleanup() }
  })

  it('交还后迟到的开录成功回执不能复活录制态或盖住草稿', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      client.session.lease = 12
      const starting = client.startDemoQuick()
      client.release(true)
      ws.receive({ type: 'state', state: { active: false, last_demo: { status: 'draft', bundle_dir: 'new' } } })
      ws.receive({ type: 'reply', rid: 1, ok: true, result: true })
      expect(await starting).toBe(false)
      expect(client.session.status.demo).toBeFalsy()
      expect(client.session.status.last_demo?.bundle_dir).toBe('new')
      expect(client.session.recordingBusy).toBe(false)
    } finally { cleanup() }
  })

  it('保存校验失败时保留录制，未勾选原帧也能标点并保存，保留手动租约', async () => {
    const { client, cleanup, ws } = await open('c')
    try {
      client.session.lease = 3
      const starting = client.startDemoQuick({ captureFrames: false, name: '演示_2' })
      ws.receive({ type: 'reply', rid: 1, ok: true, result: true })
      expect(await starting).toBe(true)
      expect(await client.startDemoQuick()).toBe(false)
      const empty = client.saveDemoQuick()
      ws.receive({ type: 'reply', rid: 2, ok: false, error: '请先录制输入或标记检查点' })
      expect(await empty).toBeNull()
      expect(client.myDemo.value).toBe(true)
      const cp = client.markDemoCheckpoint()
      ws.receive({ type: 'reply', rid: 3, ok: true, result: 1 })
      expect(await cp).toBe(1)
      const saved = client.saveDemoQuick()
      expect(JSON.parse(ws.send.mock.calls.at(-1)![0])).toMatchObject({ id: 3, name: '演示_2' })
      const result = { sequence: { steps: [] }, macro: 'demo.json', python: '' }
      ws.receive({ type: 'reply', rid: 4, ok: true, result })
      expect(await saved).toEqual(result)
      expect(client.myDemo.value).toBe(false)
      expect(client.session.lease).toBe(3)
      ws.receive({ type: 'state', state: { active: false, last_demo: { status: 'draft', bundle_dir: 'new' } } })
      expect(client.session.lastDemoResult).toBeNull()
    } finally { cleanup() }
  })

  it('无回执时关闭连接且不重放接管，销毁后无残留计时器', async () => {
    vi.useFakeTimers()
    const { client, cleanup, ws } = await open('c')
    try {
      const starting = client.startDemoQuick()
      await vi.advanceTimersByTimeAsync(5100)
      expect(await starting).toBe(false)
      expect(ws.send).toHaveBeenCalledTimes(1)
      expect(client.session).toMatchObject({ connected: false, acquiring: false, recordingBusy: false, lease: null })
    } finally { cleanup() }
    expect(vi.getTimerCount()).toBe(0)
  })
})
