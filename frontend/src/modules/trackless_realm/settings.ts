import type { components } from '../../generated/api'

type Schemas = components['schemas']
export type Lane = Schemas['RealmSnapshot']['lanes'][number]
export type RealmPreview = Schemas['RealmPreview']
export type Supply = RealmPreview['supply_ids'][number]
export type SupplyDefinition = RealmPreview['supply_catalog'][number]
export type Team = Required<Schemas['RealmTeam']>
export type Buff = Required<Schemas['RealmBuff']>
export type LaneConfig = { team: Team; buff: Buff }
export type RealmSettings = Required<Schemas['TracklessRealmConfig']> & {
  lanes: Record<Lane, LaneConfig>
  team_pool: Required<Schemas['RealmPool']>
}
type Initial = Partial<Omit<RealmSettings, 'lanes' | 'team_pool' | 'policy' | 'start'>> & {
  lanes?: Partial<Record<Lane, {team?: Partial<Team>; buff?: Partial<Buff>}>>
  team_pool?: Partial<Schemas['RealmPool']>
  policy?: Partial<Schemas['RealmPolicy']>
  start?: Partial<Schemas['RealmStart']>
}

export const lanes = ['up','middle','down'] as const
export const laneNames = { up: '上行', middle: '中行', down: '下行' } as const
export const teamModes = [
  { label: '自动配队', value: 'auto' }, { label: '套用预设', value: 'preset' },
  { label: '手动配置 4 人', value: 'manual' }, { label: '保留原队', value: 'keep' },
]
export const buffModes = [
  { label: '保留已有', value: 'keep' }, { label: '指定单个', value: 'specific' },
  { label: '拖动优先级', value: 'priority' }, { label: '智能推荐', value: 'smart' },
]
export const roles = [
  { label: '生存', value: 'sustain' }, { label: '辅助', value: 'support' },
  { label: '增益', value: 'buffer' }, { label: '均衡', value: 'balanced' },
  { label: '主输出', value: 'main_dps' }, { label: '副输出', value: 'sub_dps' },
]
export const displaySlots = (text: string) => text.replace(/未知槽位([1-4])·(?:up|middle|down)/g, '$1 号位（通用轮转）')
export const namesAsOptions = (names: readonly string[]) => names
  .filter(name => !name.startsWith('未知槽位')).map(name => ({label:name, value:name}))

function newTeam(): Team {
  return { mode:'auto', pool:'presets', preset:null, members:[null,null,null,null],
    preferred_main_dps:null, prefer:[], require_sustain:false }
}
function newBuff(): Buff {
  return { mode:'keep', selected:null, order:[], prefer:[], exclude:[], on_miss:'keep', activate:false }
}
export function newRealmSettings(input: Initial = {}): RealmSettings {
  const row = (lane: Lane): LaneConfig => ({
    team: { ...newTeam(), ...input.lanes?.[lane]?.team },
    buff: { ...newBuff(), ...input.lanes?.[lane]?.buff },
  })
  const initial: RealmSettings = {
    version:1, route:'limited', season:null, max_stations:input.route==='permanent'?10:12, max_minutes:60, stop_after:'route',
    max_attempts: input.policy?.extra_retries_per_lane ? 2 : 1,
    team_mode: input.team_pool || lanes.some(k => input.lanes?.[k]?.team) ? 'custom' : 'game',
    buff_mode: lanes.some(k => (input.lanes?.[k]?.buff?.mode ?? 'keep') !== 'keep') ? 'preferences' : 'skip',
    prefer_owned: true,
    ...input,
    start: { mode:'first_incomplete', station:null, ...input.start },
    team_pool: { presets:[1,2,3,4,5,6], exclude:[], roster:[], ...input.team_pool },
    lanes: { up:row('up'), middle:row('middle'), down:row('down') },
    policy: { feather_budget:0, allow_replace:false, claim:false, extra_retries_per_lane:0,
      // A saved explicit refusal still applies. A single confirmation with a
      // positive limit authorizes exchange when the optional flag is absent.
      exchange: input.policy?.allow_replace === true && (input.policy.feather_budget ?? 0)>0,
      ...input.policy },
  }
  // Older v1 plans included an overwrite switch. Score comparison is now unconditional.
  if ('allow_record_overwrite' in initial.policy) delete initial.policy.allow_record_overwrite
  return JSON.parse(JSON.stringify(initial))
}

export function changeTeamMode(team: Team, mode: Team['mode']) {
  if (mode === team.mode) return
  const keepsSlots = ['auto','manual'].includes(mode) && ['auto','manual'].includes(team.mode)
  Object.assign(team, { ...newTeam(), mode, preset:mode==='preset' ? 1 : null,
    ...(keepsSlots ? { members:team.members, preferred_main_dps:team.preferred_main_dps, pool:team.pool } : {}) })
}
export function hasSupplyPreference(config: RealmSettings) {
  return lanes.some(lane => {
    const buff = config.lanes[lane].buff
    return buff.mode === 'smart'
      || (buff.mode === 'specific' && !!buff.selected)
      || (buff.mode === 'priority' && buff.order.length > 0)
  })
}
export function changeBuffMode(buff: Buff, mode: Buff['mode']) {
  if (mode === buff.mode) return
  Object.assign(buff, { ...newBuff(), mode })
}

// Valid selections stay in the saved plan. Keep an unfinished field only
// in this editor so switching to game/skip never hides a validation error.
export function realmModeControls() {
  const teams = new WeakMap<LaneConfig,Team>()
  const buffs = new WeakMap<LaneConfig,Buff>()
  const pools = new WeakMap<RealmSettings,RealmSettings['team_pool']>()
  function teamSource(config: RealmSettings, mode: RealmSettings['team_mode']) {
    if (config.team_mode === mode) return
    for (const lane of lanes) {
      const row = config.lanes[lane]
      if (mode==='custom') {
        row.team = teams.get(row) ?? row.team
        teams.delete(row)
      } else if (realmIssues(newRealmSettings({lanes:{[lane]:{team:row.team}}})).length) {
        teams.set(row,row.team)
        row.team = newTeam()
      }
    }
    if (mode==='custom') {
      config.team_pool = pools.get(config) ?? config.team_pool
      pools.delete(config)
    } else if (realmIssues(newRealmSettings({team_pool:config.team_pool})).length) {
      pools.set(config,config.team_pool)
      config.team_pool = newRealmSettings().team_pool
    }
    config.team_mode=mode
  }
  function buffSource(config: RealmSettings, mode: RealmSettings['buff_mode']) {
    if (config.buff_mode === mode) return
    for (const lane of lanes) {
      const row = config.lanes[lane]
      if (mode==='preferences') {
        row.buff = buffs.get(row) ?? row.buff
        buffs.delete(row)
      } else if (realmIssues(newRealmSettings({lanes:{[lane]:{buff:row.buff}}})).length) {
        buffs.set(row,row.buff)
        row.buff = newBuff()
      }
    }
    // Carry the draft preferences across switches, never a stale consent.
    clearSupplyConsent(config)
    config.buff_mode=mode
  }
  return {teamSource,buffSource}
}
export function confirmSupplies(config: RealmSettings, checked: boolean) {
  const confirmed = checked && config.buff_mode === 'preferences' && hasSupplyPreference(config)
  config.policy.allow_replace = confirmed
  config.policy.exchange = confirmed && config.policy.feather_budget > 0
}
function clearSupplyConsent(config: RealmSettings) {
  Object.assign(config.policy, { allow_replace:false, exchange:false, feather_budget:0 })
}
export function changeRoute(config: RealmSettings, route: RealmSettings['route']) {
  const wholeRoute = config.max_stations === (config.route === 'limited' ? 12 : 10)
  config.route = route
  config.season = null
  const limit = route === 'limited' ? 12 : 10
  config.max_stations = wholeRoute ? limit : Math.min(config.max_stations, limit)
  clearSupplyConsent(config)
  if (config.start.station && config.start.station > limit) config.start.station = limit
}
export function movePriority(buff: Buff, from: number, to: number) {
  const order = buff.order
  if (from === to || from < 0 || to < 0 || from >= order.length || to >= order.length) return
  order.splice(to, 0, order.splice(from,1)[0])
}
export function updateRoster(config: RealmSettings, names: string[]) {
  const old = new Map(config.team_pool.roster.map(c => [c.name,c]))
  config.team_pool.roster = names.map(name => old.get(name) ?? { name, owned:true, available:true })
}
export function openLanes(count: number): Lane[] {
  return count === 1 ? ['up'] : count === 2 ? ['up','down'] : [...lanes]
}

function characterKey(name: string) {
  const key = name.normalize('NFKC').replace(/\s+/g,'').toLowerCase()
  return key === '明音' ? '明音凛' : key
}
export function realmIssues(config: RealmSettings): string[] {
  const errors: string[] = []
  const locks = new Map<string, Lane>()
  const excluded = new Set(config.team_pool.exclude.map(characterKey))
  const max = config.route==='limited' ? 12 : 10
  const inRange = (n: number | null | undefined, low: number, high: number) =>
    n!=null && Number.isInteger(n) && n >= low && n <= high
  if (!inRange(config.max_minutes,1,240)) errors.push('时长上限应为 1–240 分钟。')
  if (!inRange(config.max_stations,1,max)) errors.push('连打上限应为 1–'+max+' 站。')
  if (!inRange(config.max_attempts,1,2)) errors.push('每站只能尝试 1 次或 2 次。')
  if (config.start.mode==='station' && !inRange(config.start.station,1,max))
    errors.push('请填写 1–'+max+' 的起始站号。')
  if (!inRange(config.policy.feather_budget,0,600)) errors.push('幽翎羽预算应为 0–600 的整数。')
  const roster = config.team_pool.roster.map(c=>characterKey(c.name))
  if (roster.length>40) errors.push('账号角色池最多 40 人。')
  if (new Set(roster).size!==roster.length) errors.push('账号角色池有重复角色或别名。')
  if (config.team_pool.roster.some(c=>c.level!=null && !inRange(c.level,1,100)))
    errors.push('角色等级应为 1–100 的整数，也可留空。')
  if (excluded.size!==config.team_pool.exclude.length || excluded.size>100)
    errors.push('全局排除名单应在 100 人以内，且不能重复。')
  const allNames = [...roster, ...excluded]
  for (const lane of lanes) {
    const { team, buff } = config.lanes[lane]
    const label = laneNames[lane]
    const names = team.members.filter((n): n is string => !!n).map(characterKey)
    const prefer = team.prefer.map(characterKey)
    allNames.push(...names,...prefer)
    if (prefer.length>12 || new Set(prefer).size!==prefer.length)
      errors.push(label+'优先角色最多 12 人，且不能重复。')
    if (new Set(names).size !== names.length) errors.push(label+'队内有重复角色。')
    if (team.mode==='manual' && names.length!==4) errors.push(label+'请选满四人，或切换自动配队补位。')
    if (team.mode==='preset' && !inRange(team.preset,1,6)) errors.push(label+'请指定第 1–6 队预设。')
    const main = team.preferred_main_dps && characterKey(team.preferred_main_dps)
    if (team.preferred_main_dps!=null) allNames.push(main ?? '')
    if (main && names.length===4 && !names.includes(main)) errors.push(label+'主输出必须属于本队。')
    for (const name of new Set(config.team_mode==='game' ? [] : main ? [...names,main] : names)) {
      const prior = locks.get(name)
      if (prior) errors.push(label+'与'+laneNames[prior]+'角色冲突，'+name+' 已被锁定。')
      if (excluded.has(name)) errors.push(label+'锁定的 '+name+' 已被全局排除。')
      locks.set(name,lane)
    }
    if (buff.mode==='specific' && !buff.selected) errors.push(label+'请指定一个补给。')
    if (buff.mode==='priority' && !buff.order.length) errors.push(label+'请添加补给优先项。')
    if (buff.exclude.some(n => n===buff.selected || buff.order.includes(n) || buff.prefer.includes(n)))
      errors.push(label+'偏好和禁用的补给重复。')
  }
  if (allNames.some(n=>!n || n.length>40 || n.startsWith('未知槽位')))
    errors.push('角色名不能为空、超过 40 字或使用未知槽位。')
  return errors
}

export function describeRealm(raw: Initial = {}) {
  const config = newRealmSettings(raw)
  const stop = config.stop_after==='preview' ? '仅预演核对' : config.stop_after==='station'
    ? '打完一站安全停' : '最多 '+config.max_stations+' 站'
  return [config.route==='limited' ? '特别路线（限时）' : '全日路线（常驻）',
    config.start.mode==='station' ? '第 '+config.start.station+' 站起' : '最低未满星',
    stop, config.stop_after!=='preview' ? '每站最多 '+config.max_attempts+' 次' : null,
    config.team_mode==='game'?'沿用原队':'WebUI 自定义配队',
    config.buff_mode==='skip'?'不加 Buff':config.policy.allow_replace?'按偏好选 Buff':'未确认补给 · 跳过',
    config.max_minutes+' 分钟'].filter(Boolean).join(' · ')
}
