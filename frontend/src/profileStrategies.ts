import type { Routine } from './api'
import { handbook } from './guides'
import offline from './strategyCatalog.json'

export type Pack = Routine['combat']['character_profiles']
export type Profile = Pack['profiles'][number]
type Tuning = Omit<Profile, 'mechanics' | 'character'>
export type Team = { id: string; name: string; intro: string; changes: Record<string, Partial<Tuning>> }
export const profileLimit = 128 * 1024
const catalogLimit = 32 * 1024
export const catalogUrl = handbook + 'downloads/strategies.json'
export const roleNames = { balanced:'通用', support:'辅助', sub_dps:'副输出', main_dps:'主输出' }
const fields: Record<keyof Profile, string> = {
  character: '角色', role: '定位', skill_order: '技能顺序', priority: '开场优先级',
  field_seconds: '普通驻场', burst_seconds: 'Q 后保留驻场', ultimate_lock_seconds: 'Q 最短重按间隔',
  cooldown_recheck_seconds: '回场复查', enhanced_e_after_q: 'Q 后强化 E',
  repeat_e_during_burst: '爆发期间重复 E', e_settle_seconds: 'E 动作等待', q_settle_seconds: 'Q 动作等待',
  e_hold_seconds: 'E 按住时间', q_hold_seconds: 'Q 按住时间', mechanics: '特殊机制',
}

function check(valid: unknown): asserts valid {
  if (!valid) throw new Error('策略目录内容无效，请使用随助手提供的方案。')
}
function record(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v)
}
function validText(v: unknown, length: number) {
  return typeof v === 'string' && v.trim() && v.length <= length
}
function validTuning(key: string, v: unknown) {
  if (key === 'role') return typeof v === 'string' && Object.hasOwn(roleNames, v)
  if (key === 'skill_order') return Array.isArray(v) && v.length > 0 && new Set(v).size === v.length &&
    v.every(k => k === 'e' || k === 'q')
  if (key === 'enhanced_e_after_q' || key === 'repeat_e_during_burst') return typeof v === 'boolean'
  if (key === 'priority') return Number.isInteger(v) && Number(v) >= 0 && Number(v) <= 100
  // Exact per-field constraints are checked again by the assistant's ProfilePack before applying.
  return key.endsWith('_seconds') && Object.hasOwn(fields, key) && typeof v === 'number' &&
    Number.isFinite(v) && v >= 0 && v <= 60
}

export function parseCatalog(data: unknown, builtin: Pack): Team[] {
  check(record(data) && data.schema === 1 && Array.isArray(data.teams))
  if (data.builtin !== builtin.version) throw new Error('内置角色资源版本不同，请先更新助手或使用 JSON 导入。')
  check(data.teams.length > 0 && data.teams.length <= 24)
  const seen = new Set<string>()
  for (const team of data.teams) {
    check(record(team) && typeof team.id === 'string' && /^[a-z0-9-]{1,32}$/.test(team.id) && !seen.has(team.id))
    seen.add(team.id)
    check(validText(team.name, 40) && validText(team.intro, 400) && record(team.changes))
    for (const [name, changes] of Object.entries(team.changes)) {
      check(builtin.profiles.some(p => p.character === name) && record(changes))
      for (const [key, value] of Object.entries(changes)) check(validTuning(key, value))
    }
  }
  return data.teams as Team[]
}

export const localTeams = (builtin: Pack) => parseCatalog(offline, builtin)

// A user-initiated, fixed public GET. Only the catalog is read, never the operator's draft.
export async function fetchTeams(builtin: Pack, signal: AbortSignal): Promise<Team[]> {
  const response = await fetch(catalogUrl, {
    signal, credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer', cache: 'no-store',
  })
  if (!response.ok || !response.body) throw new Error('文档站未返回策略目录')
  const stream = response.body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let size = 0, text = ''
  try {
    while (true) {
      const {value, done} = await stream.read()
      if (done) break
      size += value.byteLength
      if (size > catalogLimit) throw new Error('策略目录超过 32 KiB')
      text += decoder.decode(value, { stream: true })
    }
    return parseCatalog(JSON.parse(text + decoder.decode()), builtin)
  } finally {
    await stream.cancel().catch(() => {})
  }
}

export function teamPack(team: Team, builtin: Pack): Pack {
  return {
    version: 'cloud-nte-' + builtin.version + '-' + team.id,
    profiles: builtin.profiles.map(p => ({...p, ...team.changes[p.character]})),
  }
}

function show(key: keyof Profile, value: Profile[keyof Profile]) {
  if (key === 'role') return roleNames[value as Profile['role']]
  if (typeof value === 'boolean') return value ? '开' : '关'
  if (Array.isArray(value)) return value.join(' → ').toUpperCase()
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value) + (key.endsWith('_seconds') ? ' 秒' : '')
}
export function differences(base: Profile | undefined, next: Profile) {
  if (!base) return []
  return (Object.keys(fields) as (keyof Profile)[])
    .filter(k => JSON.stringify(base[k]) !== JSON.stringify(next[k]))
    .map(k => ({ label: fields[k], before: show(k, base[k]), after: show(k, next[k]) }))
}

// The API canonicalizes aliases and rejects duplicate names before a file reaches the editor.
export function planProfiles(current: Pack, incoming: Pack, selected: string[], restore: boolean) {
  const next = new Map(incoming.profiles.map(p => [p.character, p]))
  const existing = new Map(current.profiles.map(p => [p.character, p]))
  const chosen = new Set(selected)
  const rows = incoming.profiles.map(p => {
    const old = existing.get(p.character)
    const diff = differences(old, p)
    const action = !old ? '新增' : diff.length ? '替换' : '已相同'
    const include = restore || chosen.has(p.character)
    if (include) existing.set(p.character, p)
    return { profile: p, action, diff, include }
  })
  const removed = restore ? current.profiles.filter(p => !next.has(p.character)).map(p => p.character) : []
  const pack = restore ? incoming : {version: current.version, profiles: [...existing.values()]}
  const changed = rows.filter(r => r.include && r.action !== '已相同').length
  const error = pack.profiles.length > 100 ? '合并后超过 100 个角色，请减少选择。'
    : new TextEncoder().encode(JSON.stringify(pack,null,2)).length > profileLimit ? '导出档案会超过 128 KiB，请减少选择。' : ''
  return {pack, rows, removed, error, changed,
    dirty: restore ? JSON.stringify(pack) !== JSON.stringify(current) : changed > 0}
}
