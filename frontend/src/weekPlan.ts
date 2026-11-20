import type { Routine } from './api'
import { cloneData, instanceId, type ModuleInstance, type ModuleDefinition } from './plans'
import { days } from './schedule'

export type WeekSlot = {
  id: string; weekday: number; name: string; time: string | null; automatic: boolean
  enabled: boolean; timeout_seconds: number; defaults: Routine; modules: ModuleInstance[]
}
export type WeekPlan = {
  revision: string; timezone: string; module_defaults: Record<string, Record<string, any>>
  slots: WeekSlot[]; base: Routine; sources: Record<string, { plan_id: string; timing_id: string | null }>
  more: {id:string;name:string;manual:boolean}[]; cloud_checked_today: boolean
}
export type WeekTarget = {accountId?:string;planId?:string;timingId?:string;at?:number;runToday?:boolean;settings?:boolean}
export function weekdayIn(zone: string, at = new Date()): number {
  const day = new Intl.DateTimeFormat('en-US', {timeZone:zone, weekday:'short'}).format(at).toLowerCase()
  return days.findIndex(d=>d===day) + 1
}
export function createSlot(week: WeekPlan, day: number): WeekSlot {
  return {id:instanceId(), weekday:day, name:'新时段', time:null, automatic:false, enabled:true,
    timeout_seconds:3900, defaults:cloneData(week.base), modules:[{id:instanceId(), kind:'cloud_check',
      enabled:true, params:cloneData(week.module_defaults.cloud_check)}]}
}
export function slotsForDays(slot: WeekSlot, days: number[]): WeekSlot[] {
  return [...new Set(days)].map(weekday => {
    const copy = cloneData(slot)
    copy.id = instanceId()
    copy.weekday = weekday
    copy.modules.forEach(module => { module.id = instanceId() })
    return copy
  })
}
export function copyDay(slots: WeekSlot[], from: number, to: number[]): WeekSlot[] {
  const source = slots.filter(s=>s.weekday===from)
  const result = slots.filter(s=>!to.includes(s.weekday))
  for (const day of to) for (const original of source) {
    result.push(...slotsForDays(original, [day]))
  }
  return result
}
export function weekBody(week: WeekPlan) {
  const {revision, timezone, module_defaults, slots} = week
  return {revision, timezone, module_defaults, slots}
}
export function planForPreview(slot: WeekSlot, zone: string) {
  const [hour, minute] = (slot.time || '00:00').split(':').map(Number)
  return {version:2,name:slot.name, weekday:slot.weekday, enabled:slot.enabled,
    defaults:{...slot.defaults,timezone:zone},modules:slot.modules,timeout_seconds:slot.timeout_seconds,
    timings:slot.automatic?[{id:slot.id,enabled:true,timezone:zone,cron:`${minute} ${hour} * * ${days[slot.weekday-1]}`}]:[]}
}
export function moduleSummary(module: ModuleInstance, definition?: ModuleDefinition): string {
  const p = module.params
  switch (module.kind) {
    case 'cloud_check': {
      const checks = [p.cloud.claim_daily && '领免费时长', p.cloud.redeem_expiring && `临期 ${p.cloud.expiry_days} 天`].filter(Boolean)
      return checks.length ? `每日首次 · ${checks.join(' · ')}` : '两项检查已关闭'
    }
    case 'stamina': {
      const targets = (p.default_targets || []).map((t:{target_name?:string;runs:number})=>`${t.target_name || '指定副本'} ${t.runs} 次`)
      return [p.combat_team_slot ? `第 ${p.combat_team_slot} 队` : '当前队伍',
        p.prefer_game_cultivation ? '培养优先' : targets.join('、') || '按周本配置',
        p.stamina_reserve ? `保留 ${p.stamina_reserve} 体力` : ''].filter(Boolean).join(' · ')
    }
    case 'overworld': return `第 ${p.overworld.team_slot} 队 · 最多 ${p.overworld.max_rounds} 圈`
    case 'heist': {
      const h = p.heist
      const avoidLabel = h.route === 'C'
        ? `残虹 G(${h.avoider_slot ?? h.avoider ?? '?'}号)`
        : h.avoider_slot != null
          ? `${h.avoid_method === 'g' ? '残虹 G' : h.avoid_method === 'attack' ? '浔攻击' : '翳 Shift'}(${h.avoider_slot}号)`
          : h.avoider ? `${h.avoider}避战` : '无避战'
      return [
        h.team_slot ? `第 ${h.team_slot} 队` : '当前队伍',
        `路线 ${h.route} · ${avoidLabel}`,
        h.runner_slot && `跑图 ${h.runner_slot} 号`,
        h.fighter_slots?.length && `战斗 ${h.fighter_slots.join('/')} 号`,
        h.max_rounds ? `最多 ${h.max_rounds} 轮` : '持续循环',
      ].filter(Boolean).join(' · ')
    }
    case 'city_vitality': return `${p.city.stage_name} · 最多 ${p.city.max_rounds} 轮`
    case 'witch': return p.witch.choice
    case 'gifts': return p.gifts.length ? p.gifts.map((g:{character:string;count:number})=>`${g.character} × ${g.count}`).join('、') : '尚未选择角色'
    case 'coffee': return `最多等待 ${p.coffee_wait_seconds} 秒`
    default: return definition?.help?.summary || ''
  }
}
