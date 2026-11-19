import { describe, expect, it } from 'vitest'
import { copyDay, createSlot, slotsForDays, planForPreview, weekdayIn, type WeekPlan } from './weekPlan'

const week = {
  base: { timezone:'Asia/Shanghai' },
  module_defaults: {cloud_check:{cloud:{claim_daily:true,redeem_expiring:true,expiry_days:3}}},
} as unknown as WeekPlan

describe('每周计划', ()=>{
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
})
