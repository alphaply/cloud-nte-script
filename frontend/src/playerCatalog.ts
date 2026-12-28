import type { components } from './generated/api'
import { handbook } from './guides'
import { cloneData, instanceId, newModuleParams, type ModuleCatalog, type ModuleInstance } from './plans'
import { createSlot, slotsForDays, type WeekPlan } from './weekPlan'

export type Preset = components['schemas']['RoutinePreset']
export type PresetTarget = 'recommended' | 'cultivation' | 'account'
export type PresetsView = components['schemas']['PresetsView']
export type Notice = components['schemas']['PlayerNotice']
export type NoticesView = components['schemas']['NoticesView']

export function presetAvailable(preset: Preset, catalog: ModuleCatalog) {
  return preset.modules.every(m => catalog.modules.some(d => d.kind === m.kind && d.available === true))
}

// Only override target selection. Budget, reserve and claim settings stay visible
// in the same preview that will be copied to every selected weekday.
export function withPresetTarget(preset: Preset, target: PresetTarget): Preset {
  if (target === 'recommended') return preset
  const modules = preset.modules.map(module => {
    if (module.kind !== 'stamina') return module
    const params = { ...module.params }
    if (target === 'cultivation') {
      params.auto_weekly_first = false
      params.prefer_game_cultivation = true
    } else {
      delete params.auto_weekly_first
      delete params.prefer_game_cultivation
    }
    return { ...module, params }
  })
  return { ...preset, modules }
}

export function presetModules(preset: Preset, week: WeekPlan, catalog: ModuleCatalog): ModuleInstance[] {
  if (!presetAvailable(preset, catalog)) throw new Error('方案中有不可用的模块，请选择其他方案')
  return preset.modules.map(({ kind, params }) => ({
    id: instanceId(), kind, enabled: true,
    // Schema 2 cannot carry a volleyball mode. Other modules, including auction,
    // keep their account settings unless the catalog explicitly overrides them.
    params: { ...(kind === 'volleyball' ? newModuleParams(kind, week.module_defaults[kind])
      : cloneData(week.module_defaults[kind] ?? {})), ...params },
  }))
}

export function presetSlots(preset: Preset, week: WeekPlan, catalog: ModuleCatalog) {
  const template = createSlot(week, preset.weekdays[0])
  template.name = preset.name
  template.modules = presetModules(preset, week, catalog)
  return slotsForDays(template, preset.weekdays)
}

export function noticeGuide(path: Notice['guide_path']) {
  if (path && /^[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*(?:\.html|\/)?$/.test(path)) return handbook + path
}

// Updating an unrelated pack should not make an old announcement unread.
export const noticeKey = (notice: Notice) => JSON.stringify([
  notice.id, notice.starts_at, notice.ends_at, notice.level, notice.title, notice.message, notice.guide_path,
])

export function unreadNotices(notices: Notice[], dismissed: string[]) {
  return notices.filter(n => !dismissed.includes(noticeKey(n)))
    .sort((a, b) => Number(b.level === 'warning') - Number(a.level === 'warning'))
}
