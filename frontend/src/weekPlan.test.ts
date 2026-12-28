import { describe, expect, it } from 'vitest'
import {
  applyDayToAllWeek,
  copyDay,
  createSlot,
  createUniformWeekSlots,
  createDefaultDailyWeek,
  moduleSummary,
  planForPreview,
  selectWeekSlots,
  slotsForDays,
  weekdayIn,
  type WeekPlan,
} from './weekPlan'

const week = {
  base: { timezone:'Asia/Shanghai' },
  module_defaults: {cloud_check:{cloud:{claim_daily:true,redeem_expiring:true,expiry_days:3}}},
} as unknown as WeekPlan

describe('每周计划', ()=>{
  it('按时段标识跨天选择，保留同名时段及未选参数，全选包含停用、定时和手动时段', () => {
    const slots = createUniformWeekSlots(week)
    const morning = { ...createSlot(week,1), name:slots[0].name, automatic:true, time:'08:30' }
    const other = { ...createSlot(week,1), name:slots[0].name, enabled:false }
    slots.push(morning, other)
    const before = JSON.stringify(slots)
    const all = slots.map(s => s.id)
    const partial = selectWeekSlots(slots, [slots[6].id, other.id, morning.id])
    expect(partial.days).toEqual([1,7])
    expect(partial.selected).toEqual([morning,other,slots[6]])
    expect(partial.remaining).toEqual(slots.slice(0,6))
    expect(partial.remaining[0]).toBe(slots[0])
    expect(selectWeekSlots(slots, all).remaining).toEqual([])
    expect(selectWeekSlots(slots, all.slice(1)).remaining).toEqual([slots[0]])
    expect(selectWeekSlots(slots, []).remaining).toEqual(slots)
    expect(selectWeekSlots([], all)).toEqual({ selected:[], days:[], remaining:[] })
    expect(JSON.stringify(slots)).toBe(before)
  })
  it('直领优先，关闭后沿用临期天数，已有时段不随账号默认值改变', () => {
    const cloud = {claim_daily:false, redeem_expiring:true, expiry_days:5, redeem_play_card:true}
    const account = {...week, module_defaults:{cloud_check:{cloud}}}
    const saved = createDefaultDailyWeek(account)[0].modules[0]
    cloud.redeem_play_card = false
    expect(moduleSummary(saved)).toBe('每日首次 · 直领畅玩卡 / 礼包')
    expect(moduleSummary(createSlot(account, 1).modules[0])).toBe('每日首次 · 临期 5 天')
    cloud.redeem_expiring = false
    expect(moduleSummary(createSlot(account, 1).modules[0])).toBe('云游戏检查均已关闭')
  })
  it('店长特供保留旧配置的自动锤子行为，可切换为纯挂机', () => {
    const city = {stage_name:'1-1', max_rounds:1, use_hammer:undefined as boolean | undefined}
    const mod = {...createSlot(week, 1).modules[0], kind:'city_vitality', params:{city}}
    expect(moduleSummary(mod)).toContain('抢钱队自动用锤')
    city.use_hammer = false
    expect(moduleSummary(mod)).toBe('1-1 · 纯挂机 · 最多 1 轮')
    expect(moduleSummary({...mod,params:{city:{...city,afk_build_ready:false}}})).toContain('未开启自动营业，运行时跳过')
  })
  it('starts manual and copies account settings per instance', ()=>{
    const morning=createSlot(week,1), evening=createSlot(week,1)
    morning.modules[0].params.cloud.expiry_days=8
    expect(evening.modules[0].params.cloud.expiry_days).toBe(3)
    expect(week.module_defaults.cloud_check.cloud.expiry_days).toBe(3)
    expect(morning.automatic).toBe(false)
    expect(morning.time).toBeNull()
  })
  it('copies a day independently and replaces only the chosen destinations', ()=>{
    const monday=createSlot(week,1), oldTuesday=createSlot(week,2), friday=createSlot(week,5)
    monday.time='02:00';monday.automatic=true
    const slots=copyDay([monday,oldTuesday,friday],1,[2,7])
    const tuesday=slots.find(s=>s.weekday===2)!
    expect(slots.map(s=>s.id)).not.toContain(oldTuesday.id)
    expect(slots).toContain(friday)
    expect(tuesday.modules[0].id).not.toBe(monday.modules[0].id)
    expect(planForPreview(tuesday,'Asia/Singapore').timings[0].cron).toBe('0 2 * * tue')
    tuesday.modules[0].params.cloud.expiry_days=10
    expect(monday.modules[0].params.cloud.expiry_days).toBe(3)
  })
  it('appends independent instances for selected days without replacing existing slots', ()=>{
    const existing=createSlot(week,1), form=createSlot(week,4)
    form.modules[0].enabled=false
    const added=slotsForDays(form,[1,2,3,4,5])
    const draft=[existing,...added]
    expect(draft.filter(s=>s.weekday===1)).toHaveLength(2)
    expect(new Set(draft.map(s=>s.id)).size).toBe(6)
    expect(new Set(added.map(s=>s.modules[0].id)).size).toBe(5)
    added[0].modules[0].params.cloud.expiry_days=7
    expect(added[1].modules[0].params.cloud.expiry_days).toBe(3)
    expect(added.every(s=>!s.modules[0].enabled)).toBe(true)
  })
  it('uses the natural weekday in the account timezone before game refresh', ()=>{
    const earlyMonday=new Date('2026-11-15T18:00:00Z')
    expect(weekdayIn('Asia/Shanghai',earlyMonday)).toBe(1)
    expect(weekdayIn('UTC',earlyMonday)).toBe(7)
  })
  it('applies one day across the full week and generates uniform daily routines', ()=>{
    const mon=createSlot(week,1)
    mon.name='主线日常'
    mon.time='08:30'
    mon.automatic=true
    mon.modules[0].params.cloud.expiry_days=5
    const tue=createSlot(week,2)
    const expanded=applyDayToAllWeek([mon,tue],1)
    expect(expanded).toHaveLength(7)
    expect(expanded.map(s=>s.weekday)).toEqual([1,2,3,4,5,6,7])
    expect(new Set(expanded.map(s=>s.id)).size).toBe(7)
    expect(new Set(expanded.map(s=>s.modules[0].id)).size).toBe(7)
    expect(expanded.every(s=>s.name==='主线日常' && s.time==='08:30' && s.automatic)).toBe(true)
    expanded[1].modules[0].params.cloud.expiry_days=9
    expect(expanded[0].modules[0].params.cloud.expiry_days).toBe(5)

    const uniform=createUniformWeekSlots(week,'全周固定')
    expect(uniform).toHaveLength(7)
    expect(uniform.map(s=>s.weekday)).toEqual([1,2,3,4,5,6,7])
    expect(uniform.every(s=>s.name==='全周固定')).toBe(true)
    expect(new Set(uniform.map(s=>s.id)).size).toBe(7)
  })
  it('summarizes double claim preference in stamina module summary', ()=>{
    const slot=createSlot(week,1)
    const mod={...slot.modules[0], kind:'stamina', params:{prefer_double_claim:true, stamina_reserve:20, default_targets:[]}}
    const off={...mod, params:{prefer_double_claim:false, stamina_reserve:20, default_targets:[]}}
    expect(moduleSummary(mod as never)).toContain('优先双倍')
    expect(moduleSummary(off as never)).toContain('单倍领奖')
  })
  it('summarizes priority gift recipients and respects an explicit opt-out', () => {
    for (const enabled of [true, false]) {
      const gifts = {gifts:[{character:'残虹',count:2}],auto_gift_recipients:enabled}
      const preset = createDefaultDailyWeek({...week,module_defaults:{...week.module_defaults,gifts}}, ['gifts'])
      const item = preset[0]!.modules.find(m=>m.kind==='gifts')!
      expect(moduleSummary(item)).toBe(enabled ? '残虹 × 2 · 自动补足 10 次' : '残虹 × 2')
    }
  })
  it('builds the daily preset with Wednesday and Saturday claims and independent settings', () => {
    const slots = createDefaultDailyWeek(week)
    for (const slot of slots) {
      const pearls = [3, 6].includes(slot.weekday) ? ['pearls'] : []
      expect(slot.modules.map(m=>m.kind)).toEqual(['cloud_check','coffee','courier','stamina',...pearls,
        'furniture',...(slot.weekday === 6 ? ['volleyball'] : []),'activity_rewards'])
      expect(slot.modules[3]!.params.auto_weekly_first).toBe(true)
      expect(slot.automatic).toBe(false)
    }
    const configured = {...week, module_defaults:{...week.module_defaults,
      stamina:{default_targets:[{category:'coins'}]}, gifts:{gifts:[{character:'薄荷'}]}}}
    expect(createDefaultDailyWeek(configured)[0]!.modules[3]!.params).toEqual(configured.module_defaults.stamina)
    const extended = createDefaultDailyWeek(week, ['bagel','overworld_v2','gifts'])
    expect(extended[0]!.modules.find(m=>m.kind==='gifts')!.params.auto_gift_recipients).toBe(true)
    expect(extended[0]!.modules.map(m => m.kind)).toContain('bagel')
    expect(extended[0]!.modules.map(m => m.kind)).toContain('overworld_v2')
    expect(createDefaultDailyWeek(configured,['gifts'])[0]!.modules.find(m=>m.kind==='gifts')!.params).toEqual({...configured.module_defaults.gifts,auto_gift_recipients:true})
  })
  it('keeps auction observation separate from automatic exhibition income', () => {
    const module = {...createSlot(week,1).modules[0], kind:'auction', params:{
      auction:{spend_limit:125000},
    }}
    expect(moduleSummary(module)).toBe('未启用匹配 · 不支出')
    for (const spend_limit of [0, null]) {
      expect(moduleSummary({...module,params:{auction:{spend_limit}}})).toBe('未启用匹配 · 不支出')
    }
    expect(createDefaultDailyWeek(week).flatMap(slot=>slot.modules).some(m=>m.kind==='auction')).toBe(false)
  })
  it('shows whether a weekly volleyball run will stop early', ()=>{
    const makeModule=(cap:number|null)=>({...createSlot(week,1).modules[0], kind:'volleyball' as const,
      params:{volleyball:{mode:'weekly',weekly_matches:cap}}})
    expect(moduleSummary(makeModule(null))).toContain('打完本周赛程')
    expect(moduleSummary(makeModule(1))).toContain('最多 1 场')
  })
  it('summarizes the active pickup mode even with saved slots for both modes', ()=>{
    const make=(p:Record<string,unknown>)=>({...createSlot(week,1).modules[0],kind:'overworld_v2',params:{overworld_v2:p}} as never)
    expect(moduleSummary(make({}))).toContain('优先当前队伍 · 残虹 1 号位隐身取车')
    expect(moduleSummary(make({team_slot:4,canhong_slot:2,field_member_slot:3}))).toContain('第 4 队 · 残虹 2 号位隐身取车')
    expect(moduleSummary(make({has_canhong:false,canhong_slot:3}))).toContain('当前队伍 · 1 号位直接取车')
    expect(moduleSummary(make({has_canhong:false,team_slot:1,field_member_slot:4}))).toContain('第 1 队 · 4 号位直接取车')
  })
  it('summarizes anomaly_chess mode, archetype and match count', () => {
    const make = (p: Record<string, unknown>) => ({
      ...createSlot(week, 1).modules[0],
      kind: 'anomaly_chess' as const,
      params: { anomaly_chess: p },
    })
    expect(moduleSummary(make({}))).toBe('拿满奖励并清空商店 · 常规赛 · 分解者 · 最强之盾')
    expect(moduleSummary(make({ run_mode: 'fixed_runs', mode: 'challenge', archetype: 'cotton_fluff', max_matches: 3 }))).toBe(
      '固定 3 局，不兑换 · 挑战赛 · 棉绒绒 · 最强之矛',
    )
  })
})

it('新时段、跨天复制和预览使用账号的有效超时',()=>{
  const [slot]=createDefaultDailyWeek({...week,default_timeout_minutes:93})
  expect(slot).toMatchObject({inherit_advanced:true,inherit_timeout:true,timeout_seconds:5580})
  const copied=slotsForDays({...slot,inherit_timeout:false,timeout_seconds:600},[2])[0]
  expect(planForPreview(copied,'Asia/Tokyo')).toMatchObject({inherit_advanced:true,inherit_timeout:false,timeout_seconds:600})
})
