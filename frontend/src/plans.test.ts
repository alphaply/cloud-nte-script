import { describe, expect, it } from 'vitest'
import { clonePlan, hydratePlan, planBody, type Plan, type ModuleCatalog } from './plans'

const catalog = {defaults:{gifts:[],stamina_reserve:0},modules:[{kind:'gifts',name:'赠礼',fields:['gifts']}]} as unknown as ModuleCatalog
const saved = {id:'p',revision:3,is_default:true,version:2,name:'早间',enabled:true,defaults:catalog.defaults,modules:[{id:'a',kind:'gifts',enabled:true,params:{gifts:[{character:'海月',count:1}]}}],timings:[{id:'t',cron:'0 8 * * *',timezone:'Asia/Shanghai',enabled:true}]} as Plan

describe('independent checklist drafts',()=>{
  it('keeps an explicitly cleared team and reads the default for an older module',()=>{
    const fields={...catalog,modules:[{kind:'stamina',name:'清体力',fields:['combat_team_slot']}]}
    const config={...saved,defaults:{...saved.defaults,combat_team_slot:5},modules:[
      {id:'a',kind:'stamina',enabled:true,params:{combat_team_slot:null}},
      {id:'b',kind:'stamina',enabled:true,params:{}},
    ]}
    expect(hydratePlan(config,fields).modules.map(module=>module.params.combat_team_slot)).toEqual([null,5])
  })
  it('hydrates detached parameters and submits a revision for conflict checking',()=>{
    const draft=hydratePlan(saved,catalog)
    draft.modules[0]!.params.gifts[0].count=2
    expect(saved.modules[0]!.params.gifts[0].count).toBe(1)
    expect(planBody(draft).expected_revision).toBe(3)
  })
  it('copies parameters but gives modules and disabled timings new identities',()=>{
    const copy=clonePlan(saved)
    expect(copy.id).toBeUndefined()
    expect(copy.is_default).toBeUndefined()
    expect(copy.modules[0]!.id).not.toBe('a')
    expect(copy.timings[0]).toMatchObject({enabled:false,cron:'0 8 * * *'})
    expect(copy.timings[0]!.id).not.toBe('t')
    copy.modules[0]!.params.gifts[0].count=3
    expect(saved.modules[0]!.params.gifts[0].count).toBe(1)
  })
})
