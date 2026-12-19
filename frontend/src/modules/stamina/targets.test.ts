import { describe, expect, it } from 'vitest'
import { WIKI_ITEM_ICONS } from '../../wikiItemIcons'
import { manualTarget, addTarget, matchesTarget, searchTargets, type Entry } from './targets'

const normal: Entry = {
  id:'coin', category:'coins', name:'硬币记', aliases:['钱本'], materials:[{id:'1',name:'甲硬币',icon:''}],
  icon:'', entrance:'魔术舞台', stamina_cost:40, supports_double:true, runnable:true, status_note:'',
}
const weekly: Entry = { ...normal, id:'boss', category:'weekly', name:'贵腐巢母', aliases:[],
  materials:[{id:'2',name:'空心花籽',icon:''}], entrance:'巡礼', stamina_cost:60, supports_double:false }

describe('按材料选择关卡', () => {
  it('在所有用途搜索材料、入口和别名，收藏或最近添加只展示有效关卡', () => {
    const entries = [normal,weekly]
    expect(searchTargets(entries,'花籽','coins',[])).toEqual([weekly])
    expect(searchTargets(entries,'舞台','weekly',[])).toEqual([normal])
    expect(searchTargets(entries,'钱本','saved',[])).toEqual([normal])
    expect(searchTargets(entries,'','saved',['coin'])).toEqual([normal])
    expect(searchTargets(entries,'','recent',['boss','missing','coin'])).toEqual([weekly,normal])
  })
  it('优先插入周本，已有别名只增加领奖份数，保留自选顺序', () => {
    const initial = addTarget([],normal)
    initial[0].target_name = '钱本'
    const next = addTarget(addTarget(initial,weekly),normal)
    expect(next.map(t=>t.target_name)).toEqual(['贵腐巢母','钱本'])
    expect(next.map(t=>t.runs)).toEqual([1,2])
    expect(initial[0].runs).toBe(1)
    expect(matchesTarget(normal, {...initial[0],target_name:''})).toBe(true)
    const moved = addTarget([next[1],next[0]],weekly)
    expect(moved[1]).toMatchObject({ category:'weekly',runs:2 })
  })
  it('跳过不可执行项，限制目标数和每项目标份数', () => {
    expect(addTarget([],{...weekly,runnable:false})).toEqual([])
    const full = Array(20).fill({ ...addTarget([],normal)[0],runs:50 })
    expect(addTarget(full,weekly)).toEqual(full)
    expect(addTarget(full,normal)).toEqual(full)
  })
})

it('审判官可按材料搜索，手填新追猎和周本共用份数限制与排序',()=>{
  const icon = WIKI_ITEM_ICONS['审判官']
  const materialIcon = WIKI_ITEM_ICONS['未熄的燃枝']
  expect(icon).toBe('items/Mapicon_wboss5.webp')
  expect(materialIcon).toBe('items/Weekly5.webp')
  const judge={...weekly,name:'审判官',icon,materials:[{id:'5',name:'未熄的燃枝',icon:materialIcon}]}
  expect(searchTargets([judge],'审判官','all',[])).toEqual([judge])
  expect(searchTargets([judge],'未熄的燃枝','all',[])).toEqual([judge])
  const hunter=manualTarget('hunter','  新追猎  ')
  const extra=manualTarget('weekly','新周本')
  const chosen=addTarget(addTarget(addTarget([],hunter),extra),hunter)
  expect(chosen.map(t=>[t.target_name,t.runs])).toEqual([['新周本',1],['新追猎',2]])
  expect(addTarget(chosen,manualTarget('weekly','   '))).toEqual(chosen)
})
