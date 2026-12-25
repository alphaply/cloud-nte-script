import { computed, reactive } from 'vue'

export type Region = [number, number, number, number]
export type Shape = { box: Region; label?: string; score?: number; text?: string; code?: string; crosshair?: boolean }
export const modes = { suggest: '建议', step: '单步', copilot: '协作', auto_play: 'YOLO' }
export type ToolMode = 'concise' | 'classic'
export type VisualSettings = { tool_mode: ToolMode; visual_window: number; allow_combat: boolean }
export type Mode = keyof typeof modes
export type AgentLevel = 'L0'|'L1'|'L2'|'L3'
export type AgentProgress = {
  phase: 'observe'|'model'|'receiving'|'review'|'approval'|'verify'|'execute'|'holding'|'loading'|'planning'|'verifying'
  step: number; tool?: string; minimap?: string; model_ms?: number | null; first_ms?: number | null
}
export const phases: Record<AgentProgress['phase'], string> = {
  observe: '读取新画面', model: '等待模型首段', receiving: '正在接收模型响应', review: '核对动作', approval: '等待你的确认',
  verify: '检查新画面', execute: '本地执行', holding: '持续按键中', loading: '等待转场画面',
  planning: 'Planner 正在改道', verifying: 'Planner 正在核对结果',
}
export const toolLabels: Record<string, string> = {
  move_direction: '连续移动', walk_to_point: '走向落脚点', turn_camera: '转动镜头', turn_camera_angle: '按角度转向',
  run_input_sequence: '连续键鼠操作', follow_route: '沿路线跑', hold_keys: '持续按住',
  click_point: '点击画面', click_mark: '点击编号', press_key: '按键', wait_ms: '等待画面',
  scroll: '滚动列表', drag: '鼠标拖拽', scroll_to_text: '滚动查找',
  type_text: '输入文字', find_text: '查找文字', click_text: '点击文字', zoom_inspect: '放大查看',
  read_hud_state: '检查场景', check_frame_delta: '对比画面', run_action_batch: '连续动作',
  open_weekly_list: '异象巡礼', run_auto_combat: '自动战斗', advance_dialogue: '推进对白', run_daily_module: '日常任务',
  replay_recorded_skill: '回放示范', ask_human: '询问玩家', highlight_region: '标记目标', finish_task: '汇报结果',
}
export type BatchReceipt = { tool: string; ok: boolean; summary: string; duration_ms: number; mutated: boolean }
export type ResultData = Record<string, unknown> & {
  steps?: BatchReceipt[]; executed_count?: number; total_count?: number; stopped_reason?: string
}
export type AgentMessage = {
  id: number; timestamp: number; role: 'user'|'assistant'|'tool'|'system'; kind: string; text: string
  tool_name?: string; tool_level?: AgentLevel; tool_args?: Record<string, unknown>; duration_ms?: number; pending_approval?: boolean
  first_ms?: number; model_ms?: number; reasoning_tokens?: number
  thumbnail?: string
  review?: string
  plan?: {
    verdict: 'guide'|'reroute'|'stop'|'verified'; stage: string; evidence: string
    route: string[]; checkpoint: string; based_on_step: number
  }
  tool_result?: { ok: boolean; summary: string; data: ResultData; mutated: boolean }
}
export type AgentTool = {
  name: string; level: AgentLevel; description: string; risk: 'safe'|'moderate'|'confirm'; scenes: string[]
  mutated: boolean; numbered_only?: boolean; count: number; duration_ms: number
}
export type Preset = { name: string; kind: 'openai'|'anthropic'|'gemini'; base_url: string; model: string }
export type Effort = 'auto'|'none'|'minimal'|'low'|'medium'|'high'|'xhigh'|'max'
export type EffortFormat = 'reasoning_effort'|'reasoning'
export type ModelEntry = {
  id: string; image: boolean|null; tools: boolean|null; efforts: Effort[]; effort_format: EffortFormat
}
export type ModelList = { models: ModelEntry[]; truncated: boolean }
export type AgentProfile = Preset & {
  id: string; timeout: number; has_api_key: boolean; allow_tailnet_http: boolean; effort: Effort; effort_format: EffortFormat
}
export type Profiles = { profiles: AgentProfile[]; presets: Preset[]; selected: string; planner?: string }
export type Entry = { id: number; time: string; message: string; level: 'info'|'warning'|'error' }
export type Step = { type?: string; name?: string; breakpoint?: boolean; [key: string]: unknown }
export type Presets = Record<string, Record<string, Step[]>>
export type Source = { ok: boolean; source_revision?: string; file?: string; line?: number; scope?: string; error?: string }
export type DemoInfo = {
  name: string; status: 'recording'|'saved'|'draft'; capture_frames: boolean; sanitize: boolean
  after_delay_ms: number; event_count: number; trace_count: number; frames_saved: number
  dropped_frames: number; bytes_saved: number; limit_reached: boolean
  video_size?: { width: number; height: number } | null
  bundle_dir?: string | null; manifest?: string | null; events_file?: string | null; macro_file?: string | null
}
interface Status {
  cloud_editor?: ''|'empty'|'filled'
  remaining_seconds?: number
  storage?: { root_bytes: number; tracked_bytes: number; days: number; limit_bytes: number } | null
  state: string; ready?: boolean; running?: boolean; checking_idle?: boolean; active?: boolean; owner?: string; take_request?: string
  label?: string; message?: string; step?: number; paused_step?: number; recording?: boolean; demo?: boolean
  demo_info?: DemoInfo; last_demo?: DemoInfo
  agent?: { id?: string; host: string; model: string; effort?: Effort; running: boolean; progress?: AgentProgress | null }
  planner?: { id: string; model: string; effort: Effort; busy: boolean; reason: string; failed: boolean }
  agent_paused?: boolean; source?: Source; parked_in_menu?: boolean
  approval_id?: number; agent_mode?: Mode; agent_max_steps?: number | null; agent_use_som?: boolean | null
  agent_compact_vision?: boolean | null
  agent_tool_mode?: ToolMode | null; agent_visual_window?: number | null; agent_allow_combat?: boolean | null
}
const base = new URL((import.meta.env.DEV && new URLSearchParams(location.hash.slice(1)).get('base')) || location.href)
export const readonly = !base.pathname.startsWith('/c/')
export const session = reactive({
  connected: false, hosted: false, client: '', share: '', status: {} as Status, lease: null as number|null,
  messages: [] as AgentMessage[], goal: '', logs: [] as Entry[], shapes: [] as Shape[], hits: [] as Shape[], roi: null as Region|null,
  offer: null as { x: number; y: number; label: string; cost: number }|null,
  fps: 0, live: false, feedback: '', error: false, acquiring: false, picking: false, recordingBusy: false,
})
export const mine = computed(() => !readonly && session.connected && session.lease !== null)
export const idle = computed(() => session.connected && session.status.ready && !session.status.running && !session.status.active)
export function notice(value: unknown, error = false) {
  session.feedback = value instanceof Error ? value.message : String(value)
  session.error = error || value instanceof Error
}
export async function copy(text: string) {
  try { await navigator.clipboard.writeText(text); notice('已复制到剪贴板') }
  catch { notice('剪贴板不可用，请在本机回环地址打开诊断台', true) }
}
export function endpoint(path: string) {
  const url = new URL(path, base)
  url.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:'
  return url
}

let socket: WebSocket | undefined
let serial = 0
const pending = new Map<number, { resolve: (value: any) => void; reject: (e: Error) => void }>()
export function request<T = boolean>(type: string, fields: Record<string, unknown> = {}): Promise<T> {
  const ws = socket
  if (readonly || !ws || ws.readyState !== WebSocket.OPEN) return Promise.reject(new Error('无操控连接'))
  const rid = ++serial
  return new Promise((resolve, reject) => {
    ws.send(JSON.stringify({ ...fields, type, rid }))
    pending.set(rid, { resolve, reject })
  })
}

export function sendGoal(text: string, mode: Mode, max_steps: number | null, resume = false, use_som = false, compact_vision = false, settings?: VisualSettings) {
  text = text.trim()
  if (session.status.agent?.running) return request('agent_steer', { text })
  if (resume) return request('agent_resume', { text })
  return request('agent_chat', { text, mode, max_steps, use_som, compact_vision, ...settings })
}

export function connect() {
  let retry = 0, closed = false
  async function reconnect() {
    if (session.hosted) {
      try {
        const response = await fetch('/api/v1/inspection', { cache: 'no-store', signal: AbortSignal.timeout(3000) })
        if (closed) return
        if (response.status === 401 || (response.ok && (await response.json()).console_url !== base.pathname)) {
          if (!closed) location.replace('/console')
          return
        }
      } catch { /* Reconnect after a temporary network failure. */ }
    }
    if (!closed) open()
  }
  function open() {
    const ws = socket = new WebSocket(endpoint('ws'))
    ws.onmessage = ({ data }) => {
      const msg = JSON.parse(data)
      switch (msg.type) {
        case 'hello':
          session.hosted = !readonly && Boolean(msg.hosted)
          session.client = msg.client_id
          session.logs = []
          session.messages = []
          session.goal = ''
          session.share = msg.readonly_url || ''
          session.status = msg.state
          session.connected = true
          break
        case 'state':
          session.status = msg.state
          if (msg.state.owner !== session.client || !msg.state.active) session.lease = null
          break
        case 'agent_messages': {
          if (readonly) break
          const byId = new Map((msg.reset ? [] : session.messages).map(m => [m.id, m] as const))
          for (const entry of msg.messages as AgentMessage[]) byId.set(entry.id, entry)
          session.goal = msg.goal || ''
          session.messages = [...byId.values()].filter(m => m.id >= (msg.first_id || 0)).slice(-240)
          // Incremental updates don't resend the receipts whose previews expired.
          let remaining = 12
          for (let i = session.messages.length - 1; i >= 0; i--) {
            const entry = session.messages[i]
            if (entry.thumbnail && (entry.thumbnail.length > 320000 || !entry.thumbnail.startsWith('/9j/') || --remaining < 0)) {
              delete entry.thumbnail
            }
          }
          break
        }
        case 'logs': session.logs = session.logs.concat(msg.events).slice(-200); break
        case 'overlay': session.offer = msg.offer; session.shapes = msg.shapes; break
        case 'reply': {
          const p = pending.get(msg.rid)
          pending.delete(msg.rid)
          if (msg.ok) p?.resolve(msg.result)
          else p?.reject(new Error(msg.error))
        }
      }
    }
    ws.onclose = () => {
      session.lease = null
      session.connected = false
      for (const p of pending.values()) p.reject(new Error('连接中断，不会自动重发'))
      pending.clear()
      if (!closed) retry = window.setTimeout(reconnect, 1500)
    }
  }
  open()
  const beat = window.setInterval(() => {
    if (mine.value) request<Status>('status', { id: session.lease }).then(s => {
      if (!s.active || s.owner !== session.client) session.lease = null
    }).catch(() => socket?.close())
  }, 800)
  return () => { closed = true; clearTimeout(retry); clearInterval(beat); socket?.close() }
}

export async function take() {
  if (mine.value) return release()
  if (session.status.active) {
    await request('request_take').then(() => notice('已通知操作者，待其交还后再接管')).catch(notice)
    return
  }
  session.acquiring = true
  session.picking = false
  try {
    const id = await request<number|null>('take')
    if (!id) return notice('当前未能接管，请核对控制权状态', true)
    session.lease = id
    if (!document.hasFocus()) release()
    else (document.activeElement as HTMLElement)?.blur()
  } catch (error) { notice(error) }
  finally { session.acquiring = false }
}

export function release(emergency = false) {
  const id = session.lease
  session.lease = null
  if (document.pointerLockElement) document.exitPointerLock()
  if ((id || emergency) && !readonly) request(emergency ? 'emergency' : 'return', { id }).catch(notice)
}
