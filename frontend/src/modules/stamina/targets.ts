import type { FarmTarget } from '../../api'
import type { CatalogEntry } from '../../staminaIcons'

export type Entry = CatalogEntry & { category: FarmTarget['category']; reward_verified?: boolean; panel_verified?: boolean }
export const purposes: Record<FarmTarget['category'], string> = {
  coins: '甲硬币', character_exp: '角色经验', arc_exp: '弧盘经验', ability: '异能升级',
  arc: '弧盘突破', console: '空幕', hunter: '追猎', weekly: '巡礼周本',
}

export function matchesTarget(entry: Entry, target: FarmTarget) {
  return entry.category === target.category && (
    entry.name === target.target_name || entry.aliases.includes(target.target_name || '') ||
    (!target.target_name && ['coins', 'character_exp', 'arc_exp'].includes(target.category))
  )
}

export function searchTargets(entries: Entry[], query: string, group: string, saved: string[]) {
  const term = query.trim().toLowerCase()
  if (term) return entries.filter(e =>
    [e.name, purposes[e.category], e.entrance, ...e.aliases, ...e.materials.map(m => m.name)]
      .join(' ').toLowerCase().includes(term))
  if (group === 'saved') return entries.filter(e => saved.includes(e.id))
  if (group === 'recent') return saved.map(id => entries.find(e => e.id === id)).filter((e): e is Entry => !!e)
  return group === 'all' ? entries : entries.filter(e => e.category === group)
}

export function addTarget(list: FarmTarget[], entry: Entry): FarmTarget[] {
  if (!entry.runnable) return list
  const index = list.findIndex(t => matchesTarget(entry, t))
  if (index >= 0) {
    return list.map((t, i) => i === index ? { ...t, runs: Math.min(50, t.runs + 1) } : t)
  }
  if (list.length >= 20) return list
  const next = [...list]
  const firstNormal = next.findIndex(t => t.category !== 'weekly')
  const at = entry.category === 'weekly' && firstNormal >= 0 ? firstNormal : next.length
  next.splice(at, 0, { category: entry.category, target_name: entry.name, stage: 1, runs: 1 })
  return next
}

export function manualTarget(category: Entry['category'], name:string):Entry {
  name=name.trim()
  const boss=category==='weekly'||category==='hunter'
  return {id:category+'.dynamic.'+name,category,name,aliases:[],materials:[],icon:category,entrance:name,
    stamina_cost:boss?60:40,supports_double:!boss,runnable:!!name && name.length<=80,status_note:'执行时按名称查找'}
}
