import { defaultTimeoutMinutes } from './protection'
import { describeChess } from './modules/anomaly_chess/settings'
import { describeRealm } from './modules/trackless_realm/settings'
import { auctionSummary } from './auction'
import type { Routine } from './api'
import { cloneData, instanceId, newModuleParams, type ModuleInstance, type ModuleDefinition } from './plans'
import { days } from './schedule'

export type WeekSlot = {
  inherit_advanced?:boolean; inherit_timeout?:boolean
  id: string; weekday: number; name: string; time: string | null; automatic: boolean
  enabled: boolean; timeout_seconds: number; defaults: Routine; modules: ModuleInstance[]
}
export type WeekArchive = {
  id: string; name: string; updated_at: number; timezone: string
  module_defaults: Record<string, Record<string, any>>; slots: WeekSlot[]
}
export type WeekPlan = {
  default_timeout_minutes?:number
  revision: string; timezone: string; module_defaults: Record<string, Record<string, any>>
  slots: WeekSlot[]; base: Routine; sources: Record<string, { plan_id: string; timing_id: string | null }>
  more: {id:string;name:string;manual:boolean}[]; cloud_checked_today: boolean
  archives?: WeekArchive[]
}
export type WeekTarget = {accountId?:string;planId?:string;timingId?:string;at?:number;runToday?:boolean;settings?:boolean}
export function compareWeekSlots(a: WeekSlot, b: WeekSlot) {
  return a.weekday - b.weekday || Number(b.automatic) - Number(a.automatic)
    || (a.time || '').localeCompare(b.time || '')
}
export function selectWeekSlots(slots: WeekSlot[], ids: string[]) {
  const checked = new Set(ids)
  const selected = slots.filter(s => checked.has(s.id)).sort(compareWeekSlots)
  const days = [...new Set(selected.map(s => s.weekday))]
  return { selected, days, remaining: slots.filter(s => !checked.has(s.id)) }
}
export function weekdayIn(zone: string, at = new Date()): number {
  const day = new Intl.DateTimeFormat('en-US', {timeZone:zone, weekday:'short'}).format(at).toLowerCase()
  return days.findIndex(d=>d===day) + 1
}
export function createSlot(week: WeekPlan, day: number): WeekSlot {
  return {id:instanceId(), weekday:day, name:'新时段', time:null, automatic:false, enabled:true,
    inherit_advanced:true, inherit_timeout:true, timeout_seconds:(week.default_timeout_minutes??defaultTimeoutMinutes)*60, defaults:cloneData(week.base), modules:[{id:instanceId(), kind:'cloud_check',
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
export function applyDayToAllWeek(slots: WeekSlot[], fromDay: number): WeekSlot[] {
  const others = [1, 2, 3, 4, 5, 6, 7].filter(d => d !== fromDay)
  return copyDay(slots, fromDay, others)
}
export function createUniformWeekSlots(week: WeekPlan, name = '每日日常'): WeekSlot[] {
  const defaults = week.module_defaults
  const baseModules: ModuleInstance[] = (['cloud_check', 'mail', 'coffee', 'courier', 'stamina', 'activity_rewards'] as const)
    .map(kind => ({
      id: instanceId(),
      kind,
      enabled: true,
      params: cloneData(defaults[kind] || {}),
    }))
  const template: WeekSlot = {
    id: instanceId(),
    weekday: 1,
    name,
    time: null,
    automatic: false,
    enabled: true,
    inherit_advanced:true, inherit_timeout:true, timeout_seconds:(week.default_timeout_minutes??defaultTimeoutMinutes)*60,
    defaults: cloneData(week.base),
    modules: baseModules,
  }
  return slotsForDays(template, [1, 2, 3, 4, 5, 6, 7])
}
export function createDefaultDailyWeek(week: WeekPlan, extras: string[] = []): WeekSlot[] {
  return [1, 2, 3, 4, 5, 6, 7].map(day => {
    const slot = createSlot(week, day)
    slot.name = '默认日常'
    const kinds = ['cloud_check', 'coffee', 'courier', 'stamina']
    if (day === 3 || day === 6) kinds.push('pearls')
    if (extras.includes('bagel')) kinds.push('bagel')
    kinds.push('furniture')
    if (extras.includes('overworld_v2')) kinds.push('overworld_v2')
    if (day === 6) kinds.push('volleyball')
    if (extras.includes('gifts')) kinds.push('gifts')
    kinds.push('activity_rewards')
    slot.modules = kinds.map(kind => {
      const params = newModuleParams(kind, week.module_defaults[kind])
      if (kind === 'stamina' && params.auto_weekly_first == null && !params.default_targets?.length
          && !params.weekly?.targets?.length && !params.clear_remaining
          && (!params.after_cultivation || params.after_cultivation === 'stop')) {
        params.auto_weekly_first = true
      }
      if (kind === 'gifts' && (!params.gifts?.length || params.auto_gift_recipients == null)) params.auto_gift_recipients = true
      return {id:instanceId(), kind, enabled:true, params}
    })
    return slot
  })
}
export function weekBody(week: WeekPlan) {
  const {revision, timezone, module_defaults, slots} = week
  return {revision, timezone, module_defaults, slots}
}
export function planForPreview(slot: WeekSlot, zone: string) {
  const [hour, minute] = (slot.time || '00:00').split(':').map(Number)
  return {version:2,inherit_advanced:slot.inherit_advanced,inherit_timeout:slot.inherit_timeout,name:slot.name, weekday:slot.weekday, enabled:slot.enabled,
    defaults:{...slot.defaults,timezone:zone},modules:slot.modules,timeout_seconds:slot.timeout_seconds,
    timings:slot.automatic?[{id:slot.id,enabled:true,timezone:zone,cron:`${minute} ${hour} * * ${days[slot.weekday-1]}`}]:[]}
}
export function moduleSummary(module: ModuleInstance, definition?: ModuleDefinition): string {
  const p = module.params
  switch (module.kind) {
    case 'cloud_check': {
      const gifts = p.cloud.redeem_play_card ? '直领畅玩卡 / 礼包'
        : p.cloud.redeem_expiring && `临期 ${p.cloud.expiry_days} 天`
      const checks = [p.cloud.claim_daily && '领免费时长', gifts].filter(Boolean)
      return checks.length ? `每日首次 · ${checks.join(' · ')}` : '云游戏检查均已关闭'
    }
    case 'stamina': {
      const targets = (p.default_targets || []).map((t:{target_name?:string;runs:number})=>`${t.target_name || '指定副本'} ${t.runs} 份`)
      return [p.combat_team_slot ? `第 ${p.combat_team_slot} 队` : '当前队伍',
        p.auto_weekly_first ? '周本优先 · 随机界域' : p.prefer_game_cultivation ? '培养优先' : targets.join('、') || '按周本配置',
        p.prefer_double_claim !== false ? '优先双倍' : '单倍领奖',
        p.stamina_reserve ? `保留 ${p.stamina_reserve} 体力` : ''].filter(Boolean).join(' · ')
    }
    case 'overworld': return `${p.overworld?.team_slot ? `第 ${p.overworld.team_slot} 队` : '当前队伍'} · 最多 ${p.overworld.max_rounds} 圈`
    case 'overworld_v2': {
      const v2 = p.overworld_v2
      const useCanhong = v2?.has_canhong !== false
      const team = v2?.team_slot ? `第 ${v2.team_slot} 队` : useCanhong ? '优先当前队伍' : '当前队伍'
      const driver = useCanhong ? `残虹 ${v2?.canhong_slot ?? 1} 号位隐身取车` : `${v2?.field_member_slot ?? 1} 号位直接取车`
      return [team, driver, `取车重试 ${v2?.max_pickup_retries ?? 2} 次`].join(' · ')
    }
    case 'heist': {
      const h = p.heist
      return [h.team_slot ? `第 ${h.team_slot} 队` : '当前队伍',
        h.route==='C'?'路线 C · 1 号残虹点按 G · 3 号薄荷跑图 · 4 号早雾战斗':'路线 B · 1 号翳避战 · 3 号薄荷跑图 · 4 号早雾战斗', h.max_rounds===null?'持续连跑':`${h.max_rounds??1} 轮`].join(' · ')
    }
    case 'auction': return auctionSummary(p.auction)
    case 'city_vitality':
      if (p.city.afk_build_ready === false) return `${p.city.stage_name} · 未开启自动营业，运行时跳过`
      return `${p.city.stage_name} · ${p.city.use_hammer === false ? '纯挂机' : '抢钱队自动用锤'} · 最多 ${p.city.max_rounds} 轮`
    case 'volleyball': {
      const v = p.volleyball ?? {}
      if ((v.mode ?? 'weekly') === 'weekly') {
        const parts = [v.weekly_matches ? `周常联赛 · 最多 ${v.weekly_matches} 场` : '周常联赛 · 打完本周赛程']
        if (v.upgrade_talent) parts.push('自动提才能')
        return parts.join(' · ')
      }
      if (v?.mode === 'experience') return '刷经验'
      return v?.limit === 'minutes' ? `自动闯关 · ${v.minutes} 分钟` : `自动闯关 · ${v?.matches ?? 3} 局`
    }
    case 'anomaly_chess': return describeChess(p.anomaly_chess ?? {})
    case 'trackless_realm': return describeRealm(p.trackless_realm)
    case 'witch': return p.witch.choice
    case 'gifts': {
      const names = (p.gifts || []).map((g:{character:string;count:number})=>`${g.character} × ${g.count}`).join('、')
      return [names, p.auto_gift_recipients ? '自动补足 10 次' : ''].filter(Boolean).join(' · ') || '未配置，运行时跳过'
    }
    case 'coffee': return `最多等待 ${p.coffee_wait_seconds} 秒`
    default: return definition?.help?.summary || ''
  }
}
