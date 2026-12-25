import { afterEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

async function mountConsole(path: string) {
  vi.stubGlobal('location', new URL(`http://127.0.0.1:9876/${path}/token/`))
  const client = await import('./wsClient')
  const { default: ConsoleApp } = await import('./ConsoleApp.vue')
  client.session.connected = true
  client.session.live = true
  client.session.status = { state: 'WATCH_IDLE', ready: true }
  return { client, render: () => renderToString(h(ConsoleApp)) }
}

afterEach(() => { vi.unstubAllGlobals(); vi.resetModules() })

it('精简顶栏提供核心三键与结束会话，默认收起抽屉且无底栏', async () => {
  const { render } = await mountConsole('c')
  const html = await render()
  for (const label of ['接管操控', '录制示范', '抽屉', '结束会话', '观察中']) {
    expect(html).toContain(label)
  }
  expect(html).not.toContain('class="status-bar"')
  expect(html).not.toContain('class="stage-heading')
  expect(html).not.toContain('YOLO')
  expect(html).toContain('aria-expanded="false"')
  // Specialized police camp route recording is separated from demo recording.
  expect(html).toContain('警车营地路线录制（专项）')
})

it('只读旁观页面不含任何可交互控件并保留执行日志', async () => {
  const { render } = await mountConsole('ro')
  const html = await render()
  expect(html).toContain('只读观看')
  expect(html).toContain('执行日志')
  expect(html).not.toMatch(/<(button|input|textarea)\b/)
})

it('录制中顶栏胶囊变为红态并显示停止保存与标点按钮', async () => {
  const { client, render } = await mountConsole('c')
  client.session.client = 'here'
  client.session.lease = 8
  client.session.status = {
    state: 'RECORDING',
    ready: true,
    active: true,
    owner: 'here',
    recording: true,
    demo: true,
    demo_info: {
      name: 'demo', status: 'recording', capture_frames: true, sanitize: true,
      after_delay_ms: 300, event_count: 3, trace_count: 2, frames_saved: 5,
      dropped_frames: 0, bytes_saved: 1024, limit_reached: false,
    },
  }
  const html = await render()
  expect(html).toContain('录制中')
  expect(html).toContain('5 帧')
  expect(html).toContain('停止保存')
  expect(html).toContain('标点')
  client.session.lease = null
  const other = await render()
  expect(other).not.toContain('停止保存')
  expect(other).not.toContain('标记检查点')
  expect(other).toContain('其他页面正在录制')
})

it('待审批时自动展开抽屉并切到 Agent 标签', async () => {
  const { client, render } = await mountConsole('c')
  client.session.status = { state: 'AGENT_WAITING_APPROVAL', ready: true, approval_id: 9 }
  const html = await render()
  expect(html).toContain('等待审批')
  expect(html).toContain('dot pending')
  expect(html).toContain('aria-expanded="true"')
})

it('启动页把游戏账号与启动诊断放在默认折叠的模型配置之前', async () => {
  const { readFileSync } = await import('node:fs')
  const { fileURLToPath } = await import('node:url')
  const path = fileURLToPath(new URL('../InspectionLauncher.vue', import.meta.url))
  const src = readFileSync(path, 'utf-8')
  const formIdx = src.indexOf('<form v-if="accounts.length"')
  const modelIdx = src.indexOf('<details class="profile-setup profile-fold">')
  expect(formIdx).toBeGreaterThan(0)
  expect(modelIdx).toBeGreaterThan(formIdx)
  expect(src).toContain('高级：预先配置游戏 Agent 模型（可选）')
  expect(src).not.toMatch(/<details class="profile-setup profile-fold"[^>]*open/)
})
