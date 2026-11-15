import type { components } from './generated/api'
export type Account = components['schemas']['AccountView']
export type AuthStatus = components['schemas']['AuthStatus']
export type Run = components['schemas']['RunView']
export type Schedule = components['schemas']['ScheduleView']
export type RunEvent = components['schemas']['EventView']
export type QueueStats = components['schemas']['CloudQueueStats']
export type AccountActivity = components['schemas']['AccountActivity']
type ResolvedDefaults<T> = T extends (infer U)[] ? ResolvedDefaults<U>[] : T extends object ? {[K in keyof T]-?: ResolvedDefaults<NonNullable<T[K]>>} : T
export type Routine = ResolvedDefaults<components['schemas']['RoutineConfig']>
export type FarmTarget = ResolvedDefaults<components['schemas']['FarmTarget']>
export type PlanResolution = components['schemas']['PlanResolution']
export type Task = { id: string; name: string; description: string; schedulable: boolean; params_schema: { properties: Record<string, { type: string; default?: unknown; minimum?: number; maximum?: number }> } }

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const result = await fetch('/api/v1' + path, { method, credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) })
  if (!result.ok) {
    const payload = await result.json().catch(() => ({}))
    if (result.status === 401) window.dispatchEvent(new Event('auth-expired'))
    throw new Error(typeof payload.detail === 'string' ? payload.detail : '请求失败，请检查输入')
  }
  return result.json()
}

export const statusLabels: Record<string, string> = { queued: '排队中', running: '正在运行', waiting_login: '等待登录', succeeded: '已完成', skipped: '已跳过', failed: '失败', cancelled: '已取消', interrupted: '已中断', ready: '已登录', required: '需登录', unknown: '未绑定' }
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
