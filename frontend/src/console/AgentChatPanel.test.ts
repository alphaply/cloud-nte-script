import { afterEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

async function panel() {
  vi.stubGlobal('location', new URL('http://localhost:9876/c/token/'))
  const { session } = await import('./wsClient')
  const { default: Panel } = await import('./AgentChatPanel.vue')
  session.connected = true
  session.status = { state: 'WATCH_IDLE', ready: true, agent: { host: 'local', model: 'test-vlm', running: false } }
  return { session, render: () => renderToString(h(Panel)) }
}

afterEach(() => { vi.unstubAllGlobals(); vi.resetModules() })

it('双模型执行中保持两套档案可切换，标出建议和依据，规划内容只作文本', async () => {
  const { session, render } = await panel()
  session.status.running = true
  session.status.agent!.running = true
  session.status.agent_tool_mode = 'classic'
  session.status.planner = { id: 'two', model: 'group/deepseek', effort: 'high', busy: true, reason: '受阻改道', failed: false }
  session.messages = [{
    id: 1, timestamp: 1, role: 'assistant', kind: 'plan', text: '找楼梯', review: '受阻改道',
    plan: { verdict: 'reroute', stage: '找楼梯', evidence: '有侧墙', route: ['先退后', '<b>再横移</b>'], checkpoint: '到平台', based_on_step: 4 },
  }]
  const html = await render()
  expect(html).toContain('Planner · 受阻改道')
  expect(html).toContain('验收 · 到平台')
  expect(html).toContain('&lt;b&gt;再横移&lt;/b&gt;')
  for (const name of ['当前模型档案', '规划模型档案']) {
    const tag = html.match(new RegExp('<select aria-label="' + name + '"[^>]*>'))?.[0]
    expect(tag).toBeTruthy()
    expect(tag).not.toContain('disabled')
  }
})

it('单模型只显示执行档案，运行中标出本步给模型的方向，停止即清除', async () => {
  const { session, render } = await panel()
  const minimap = '角色三角 12点 · 任务圆点 5点半 · 圆点在镜头正后方'
  session.status.agent!.running = true
  session.status.agent_tool_mode = 'classic'
  session.status.agent!.progress = { step: 2, phase: 'model', minimap }
  const html = await render()
  expect(html).not.toContain('规划模型档案')
  expect(html).toContain('显示规划模型设置')
  expect(html).toContain(minimap)
  session.status.agent!.running = false
  expect(await render()).not.toContain(minimap)
})

it('模型回复只渲染加粗，不执行标签或链接', async () => {
  const { session, render } = await panel()
  session.messages = [{ id: 1, role: 'assistant', kind: 'reply', timestamp: 1, text: '**异象巡礼** **<b>0/3</b>** [打开](javascript:x)' }]
  const html = await render()
  expect(html).toContain('<strong>异象巡礼</strong>')
  expect(html).toContain('&lt;b&gt;0/3&lt;/b&gt;')
  expect(html).not.toContain('href="javascript:')
})

it('空闲态默认折叠高级参数，显示简明模式与目标输入', async () => {
  const { render } = await panel()
  const html = await render()
  for (const label of ['模型与高级设置', '模型配置', 'test-vlm', '可能计费', '建议', '单步', '协作', '自动托管', '发送目标']) {
    expect(html).toContain(label)
  }
  expect(html).toMatch(/<details class="advanced-fold">(?!.*open)/)
  expect(html).not.toContain('YOLO')
  expect(html).not.toContain('停止 Agent')
  expect(html).toContain('aria-label="持续执行" aria-pressed="true"')
  expect(html).toContain('省流 720p')
  expect(html).toContain('输入本轮目标')
  expect(html).not.toContain('常用目标')
  expect(html).not.toContain('自动推进当前剧情任务')
  expect(html).not.toContain('class="examples"')
  expect(html).toContain('不弹审批')
  expect(html).toContain('消耗游戏资源')
  expect(html).not.toContain('敏感操作需确认')
})

it('未发送的动作显示具体原因，状态行不重复相同原因', async () => {
  const { session, render } = await panel()
  const reason = '手机菜单已关闭或图标发生变化'
  session.messages = [
    { id: 1, role: 'tool', kind: 'interrupted', timestamp: 1, text: '未发送输入 · ' + reason, tool_name: 'open_weekly_list' },
    { id: 2, role: 'system', kind: 'status', timestamp: 2, text: reason },
  ]
  const html = await render()
  expect(html).toContain('异象巡礼 · 操作中断')
  expect(html).toContain('未发送输入 · ' + reason)
  expect(html.split(reason)).toHaveLength(2)
})

it('默认直接看图，按序显示微批回执与本地技能标签', async () => {
  const { session, render } = await panel()
  const steps = [{ tool: 'turn_camera_angle', ok: true, summary: '已转向', duration_ms: 56, mutated: true }]
  session.messages = [
    { id: 1, role: 'tool', kind: 'tool_result', timestamp: 1, text: '微批执行 1/2 步，已停止：转场', tool_name: 'run_action_batch',
      tool_result: { ok: false, data: { steps }, summary: '转场', mutated: true } },
    { id: 2, role: 'tool', kind: 'tool_result', timestamp: 2, text: '战斗结束', tool_name: 'run_auto_combat', tool_level: 'L2',
      tool_result: { ok: true, data: {}, summary: '战斗结束', mutated: true } },
  ]
  const html = await render()
  expect(html).toContain('直接看图')
  expect(html).not.toContain('undefined ms')
  expect(html).toContain('自动托管移动、对话和战斗')
  for (const label of ['微批子步骤', 'turn_camera_angle', '已转向', '56 ms', '已停止：转场', 'L2 本地技能']) {
    expect(html).toContain(label)
  }
})

it('运行中仅当前待审批卡可用，模型文本和工具参数按纯文本渲染', async () => {
  const { session, render } = await panel()
  session.status.state = 'AGENT_WAITING_APPROVAL'
  session.status.agent!.running = true
  session.status.approval_id = 3
  session.messages = [
    { id: 1, role: 'assistant', kind: 'summary', timestamp: 1, text: '<script>unsafe</script>' },
    { id: 2, role: 'tool', kind: 'tool_result', timestamp: 2, text: '找到目标', duration_ms: 42, tool_name: 'find_text',
      tool_result: { ok: true, data: {}, summary: '找到目标', mutated: false } },
    { id: 3, role: 'assistant', timestamp: 3, kind: 'approval_request', pending_approval: true,
      tool_name: 'click_text', tool_args: { query: '<b>领取</b>' }, text: '含敏感操作' },
  ]
  const html = await render()
  for (const label of ['允许此次', '拒绝并说明', '中途纠偏', '停止 Agent', 'click_text', '42 ms', '找到目标']) {
    expect(html).toContain(label)
  }
  expect(html).not.toContain('<script>unsafe')
  expect(html).toContain('&lt;b&gt;领取')
  session.status.approval_id = 4
  expect(await render()).not.toContain('允许此次')
})

it('停留检查不阻塞新目标或手动继续，保持模型与工具计时独立', async () => {
  const { session, render } = await panel()
  Object.assign(session.status, { running: true, checking_idle: true, agent_paused: true, agent_mode: 'auto_play' })
  session.messages = [{ id: 3, role: 'assistant', kind: 'summary', text: '已选择', timestamp: 3, first_ms: 1500, duration_ms: 22100 }]
  const html = await render()
  expect(html).toContain('<button>继续执行')
  expect(html).toContain('首段 1.5 秒')
  expect(html).toContain('模型 22.1 秒')
  session.status.checking_idle = false
  expect(await render()).toMatch(/<button disabled>继续执行/)
})

it('接管期间禁用继续按钮，交还后显示原等级并等待手动继续', async () => {
  const { session, render } = await panel()
  Object.assign(session.status, { state: 'HUMAN_PAUSED_AGENT', active: true, agent_paused: true, agent_mode: 'step' })
  expect(await render()).toMatch(/<button disabled>继续执行/)
  session.status.active = false
  const html = await render()
  expect(html).toContain('原等级（单步）')
  expect(html).toContain('<button>继续执行')
})

it('默认简洁模式显示视觉窗口和可选战斗辅助，隐藏已保存的规划档案', async () => {
  const { session, render } = await panel()
  session.status.planner = { id: 'two', model: 'test', effort: 'auto', busy: false, reason: '', failed: false }
  const html = await render()
  expect(html).toContain('简洁模式')
  expect(html).toContain('经典技能模式')
  expect(html).toContain('战斗辅助')
  expect(html).toContain('aria-label="视觉窗口"')
  expect(html).toMatch(/<option[^>]*value="4"[^>]*selected[^>]*>看 4 帧/)
  expect(html).not.toContain('规划模型档案')
  expect(html).not.toContain('双模型可能分别计费')
  expect(html).not.toContain('视觉编号</option>')
})

it('在可折叠的工具回执中延迟加载脱敏画面', async () => {
  const { session, render } = await panel()
  session.messages = [{
    id: 2, role: 'tool', kind: 'tool_result', timestamp: 2, text: '等待结束', tool_name: 'wait_ms',
    thumbnail: '/9j/AA==', tool_result: { ok: true, summary: '等待结束', data: { unchanged: true }, mutated: false },
  }]
  const html = await render()
  expect(html).toContain('画面变化小')
  expect(html).toMatch(/<details class="receipt"[^>]*>.*<img[^>]+data:image\/jpeg;base64,\/9j\/AA==.*loading="lazy".*<\/details>/s)
})
