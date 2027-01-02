import type { components } from './generated/api'
export type Account = components['schemas']['AccountView']
export type AccountDeletion = components['schemas']['AccountDeletion']
export type AuthStatus = components['schemas']['AuthStatus']
export type Run = components['schemas']['RunView']
export type RunSummary = components['schemas']['RunSummary']
export type RunPage = components['schemas']['RunPage']
export type Schedule = components['schemas']['ScheduleView']
export type RunEvent = components['schemas']['EventView']
export type QueueStats = components['schemas']['CloudQueueStats']
export type AccountActivity = components['schemas']['AccountActivity']
export type UpdateStatus = components['schemas']['UpdateStatusView']
export type UpdateSettingsInput = components['schemas']['UpdateSettingsInput']
export type UpdateApplyResult = components['schemas']['UpdateApplyResponse']
type ResolvedDefaults<T> = T extends (infer U)[] ? ResolvedDefaults<U>[] : T extends object ? {[K in keyof T]-?: ResolvedDefaults<NonNullable<T[K]>>} : T
export type Routine = Omit<ResolvedDefaults<components['schemas']['RoutineConfig']>, 'combat_team_slot' | 'heist' | 'overworld'> & {
  heist: Omit<ResolvedDefaults<components['schemas']['HeistConfig']>, 'team_slot' | 'runner_slot' | 'avoider_slot' | 'fighter_slots'>
    & Pick<components['schemas']['HeistConfig'], 'team_slot' | 'runner_slot' | 'avoider_slot' | 'fighter_slots'>
  overworld: Omit<ResolvedDefaults<components['schemas']['OverworldConfig']>, 'team_slot'> & { team_slot?: number | null }
  combat_team_slot?: number | null
  prefer_double_claim?: boolean
}
export type VisionLLMConfig = {
  enabled: boolean
  base_url: string
  model: string
  timeout_seconds: number
  api_key_configured: boolean
}
export type FarmTarget = ResolvedDefaults<components['schemas']['FarmTarget']>
export type PlanResolution = components['schemas']['PlanResolution']
export type Task = { id: string; name: string; description: string; schedulable: boolean; params_schema: { properties: Record<string, { type: string; default?: unknown; minimum?: number; maximum?: number }> } }

export const shareId = typeof location !== 'undefined' ? location.pathname.match(/^\/s\/([a-f0-9]{32})\/?$/)?.[1] : undefined
export const apiPath = (path:string) => `/api/v1${shareId?'/s/'+shareId:''}${path}`
export async function bootstrapShare() {
  if(!shareId)return
  const key=new URLSearchParams(location.hash.slice(1)).get('key')
  if(!key)return
  const result=await fetch(`/api/v1/shares/${shareId}/session`,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:key})})
  if(!result.ok)throw new Error('分享链接已失效，请向账号管理者索取新链接')
  history.replaceState(null,'',location.pathname+'#/overview')
}

export async function api<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const result = await fetch(apiPath(path), { method, signal, credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) })
  if (!result.ok) {
    const payload = await result.json().catch(() => ({}))
    if (result.status === 401) window.dispatchEvent(new Event('auth-expired'))
    throw new Error(typeof payload.detail === 'string' ? payload.detail : '请求失败，请检查输入')
  }
  return result.json()
}

// Bound the entire read, including the response body. Never retry a mutating request.
export async function readApi<T>(path: string, controller = new AbortController()): Promise<T> {
  const timer = setTimeout(() => controller.abort(), 10000)
  try {
    return await api<T>(path, 'GET', undefined, controller.signal)
  } catch (error) {
    if (controller.signal.aborted) throw new Error('读取超时，请检查执行引擎状态后重试')
    throw error
  } finally {
    clearTimeout(timer)
  }
}

export const statusLabels: Record<string, string> = { queued: '排队中', running: '正在运行', waiting_login: '等待登录', succeeded: '已完成', partial: '部分完成', skipped: '已跳过', failed: '失败', cancelled: '已取消', interrupted: '已中断', ready: '已登录', required: '需登录', unknown: '未绑定' }
export const timeLabel = (value?: number | null) => value ? new Date(value * 1000).toLocaleString('zh-CN', { hour12: false }) : '—'
export function defaults(task?: Task): Record<string, unknown> {
  return Object.fromEntries(Object.entries(task?.params_schema.properties || {}).map(([key, value]) => [key, value.default]))
}
export function normalizedPoint(rect: {left:number;top:number;width:number;height:number}, x:number,y:number) {
  return { x: Math.max(0, Math.min(1, (x - rect.left) / rect.width)), y: Math.max(0, Math.min(1, (y - rect.top) / rect.height)) }
}
export function browserPoint(point: {x:number;y:number}, region: {x:number;y:number;width:number;height:number}, viewport: {width:number;height:number}) {
  return {x:(region.x+point.x*region.width)/viewport.width,y:(region.y+point.y*region.height)/viewport.height}
}

export const taygedoTasks = {
  app_signin: 'APP 签到', game_signin: '异环签到', coin_tasks: '金币任务', cloud_duration: '云时长',
}
export type TaygedoTask = keyof typeof taygedoTasks
export type TaygedoConfig = {
  name: string
  note: string
  enabled: boolean
  daily_time: string
  tasks: Record<TaygedoTask, boolean>
}
type TaygedoResults = Partial<Record<TaygedoTask, {status: string, message: string}>>
export type TaygedoAccount = TaygedoConfig & {
  id: string
  phone: string
  auth_status: 'ready' | 'unknown' | 'required'
  last_status: string
  today_status: string
  today: TaygedoResults
  last_run_at: number | null
  next_run_at: number | null
}
export type TaygedoLog = {
  id: string
  source: string
  started_at: number
  status: string
  details: TaygedoResults
  error: string
}
export function taygedoConfig(row?: TaygedoAccount): TaygedoConfig {
  return {
    name: row?.name ?? '', note: row?.note ?? '', enabled: row?.enabled ?? true,
    daily_time: row?.daily_time ?? '09:00',
    tasks: row ? { ...row.tasks } : {
      app_signin: true, game_signin: true, coin_tasks: false, cloud_duration: true,
    },
  }
}
