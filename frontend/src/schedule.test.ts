import { describe, expect, it } from 'vitest'
import { parseTiming, scheduleLabel, timingCron, type Timing } from './schedule'
import { commonTasks } from './taskOptions'
import type { Task } from './api'

describe('automatic run time rules',()=>{
  it('writes Monday and Sunday as explicit APScheduler weekday names',()=>{
    const value:Timing={frequency:'weekly',time:'05:10',weekdays:['sun','mon'],custom:''}
    expect(timingCron(value)).toBe('10 5 * * mon,sun')
    expect(scheduleLabel(timingCron(value))).toBe('周一、周日 05:10')
    expect(parseTiming('10 5 * * 0,6').weekdays).toEqual(['mon','sun'])
  })
  it('handles midnight, daily and working day rules',()=>{
    expect(scheduleLabel('0 0 * * *')).toBe('每天 00:00')
    expect(timingCron(parseTiming('30 7 * * mon-fri'))).toBe('30 7 * * mon-fri')
    expect(scheduleLabel('30 7 * * 0-4')).toBe('周一至周五 07:30')
  })
  it.each(['*/20 8-20 * * *','0 9 1 * *','0 9 * */2 mon','0 9 * * fri-sun'])(
    'preserves a pre-existing advanced rule verbatim: %s',cron=>{
      expect(parseTiming(cron).frequency).toBe('custom')
      expect(timingCron(parseTiming(cron))).toBe(cron)
    })
  it('rejects empty weekly selection and invalid time without emitting a schedule',()=>{
    expect(()=>timingCron({...parseTiming('0 9 * * mon'),weekdays:[]})).toThrow('至少选择一天')
    expect(()=>timingCron({...parseTiming('0 9 * * *'),time:'25:00'})).toThrow('有效的运行时间')
  })
})

it('keeps probes and manual login out of ordinary run and schedule choices',()=>{
  const task=(id:string,schedulable=true):Task=>({id,name:id,description:'',schedulable,params_schema:{properties:{}}})
  const all=[task('browser_probe'),task('login',false),task('weekly_boss'),task('daily_routine'),task('gift_inventory',false)]
  expect(commonTasks(all).map(t=>t.id)).toEqual(['daily_routine'])
  expect(commonTasks(all,true).map(t=>t.id)).toEqual(['daily_routine'])
  expect(commonTasks([...all,task('account_status'),task('cultivation_plan'),task('stamina_farm'),task('city_vitality'),task('cloud_time')],true).map(t=>t.id)).toEqual(['daily_routine','city_vitality','cloud_time'])
})
