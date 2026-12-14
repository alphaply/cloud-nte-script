import { cloneData, instanceId, newModuleParams, type ModuleInstance } from './plans'
import { createSlot, type WeekPlan, type WeekSlot } from './weekPlan'
import { dayLabels } from './schedule'

export type DayChoice = {
  day: number
  slotId: string | null
  selected: boolean
  locked: boolean
}

export function moduleDays(slots: WeekSlot[], kind: string): DayChoice[] {
  return dayLabels.map((_, index) => {
    const day = index + 1
    const options = slots.filter(s => s.enabled && s.weekday === day)
    const active = options.flatMap(s => s.modules.filter(m => m.kind === kind && m.enabled).map(() => s))
    return {
      day, selected: active.length > 0,
      // A single active occurrence is unambiguous even on a day with several slots.
      slotId: active[0]?.id ?? (options.length === 1 ? options[0].id : null),
      locked: active.length > 1,
    }
  })
}

export function gameWeekday(slot: WeekSlot) {
  return slot.automatic && slot.time && Number(slot.time.slice(0, 2)) < slot.defaults.refresh_hour
    ? (slot.weekday + 5) % 7 + 1 : slot.weekday
}

export function inspectDay(slots: WeekSlot[], kind: string, day: DayChoice, update: boolean) {
  const options = slots.filter(s => s.enabled && s.weekday === day.day)
  const slot = options.find(s => s.id === day.slotId)
  const matches = slot?.modules.filter(m => m.kind === kind) ?? []
  const current = matches.find(m => m.enabled)
  const item = current ?? matches[0]
  const last = current && slot?.automatic && slot.modules.filter(m => m.enabled).length === 1
  let action = '不安排'
  let error = ''
  if (day.locked) action = '多处已有，保留原样'
  else if (!day.selected) {
    if (current) action = last ? '移出并关闭空时段定时' : '移出，保留参数'
  } else if (!slot && options.length) error = '请选择时段'
  else if (!slot) action = '新建手动时段'
  else if (current) action = update ? '更新参数' : '保留'
  else if (matches.length > 1) error = '有多份停用配置，请逐日编辑'
  else if (item) action = '恢复'
  else if (slot.modules.length >= 50) error = '时段已满，请逐日编辑'
  else action = '添加'
  const changed = !day.locked && !error && (day.selected !== !!current || (update && day.selected))
  return { day, slot, options, current, item, action, error, changed }
}

export function mergeWeekModule(
  week: WeekPlan, kind: string, days: DayChoice[], params?: ModuleInstance['params'],
): WeekSlot[] {
  const edits = days.map(day => inspectDay(week.slots, kind, day, params !== undefined))
  if (edits.some(e => e.error)) throw new Error('请先处理时段冲突')
  const result = [...week.slots]
  for (const edit of edits.filter(row => row.changed)) {
    const { slot, day, item } = edit
    const next = slot ? cloneData(slot) : {
      ...createSlot(week, day.day), name: '日常安排', modules: [] as ModuleInstance[],
    }
    if (item) {
      const target = next.modules.find(m => m.id === item.id)!
      target.enabled = day.selected
      if (params && day.selected) target.params = cloneData(params)
    } else {
      const module = {
        id: instanceId(), kind, enabled: true,
        params: params ? cloneData(params) : newModuleParams(kind, week.module_defaults[kind]),
      }
      if (kind === 'cloud_check') next.modules.unshift(module)
      else {
        const beforeRewards = next.modules.findIndex(m => m.kind === 'activity_rewards')
        next.modules.splice(beforeRewards < 0 ? next.modules.length : beforeRewards, 0, module)
      }
    }
    // Empty automatic slots must not keep submitting empty plans. Preserve the clock and settings.
    if (!next.modules.some(m => m.enabled)) next.automatic = false
    if (slot) result[result.indexOf(slot)] = next
    else result.push(next)
  }
  return result
}
