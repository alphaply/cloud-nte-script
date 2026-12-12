import { expect, it } from 'vitest'
import { dashboardReads, pollDue, type UpdatedAt } from './dashboardPolling'

it('空闲账号页每分钟少于 30 次读取，后台降频',()=>{
  const last:UpdatedAt={active:0,accounts:0,history:0,diagnostics:0,schedules:0}
  let requests=0
  for(let now=2500;now<=60000;now+=2500) {
    if(!pollDue(now,last,false,false)) continue
    last.active=now
    const reads=dashboardReads('accounts',now,last,false,false)
    requests+=1+Object.values(reads).filter(Boolean).length
    for(const name of ['accounts','history','diagnostics','schedules'] as const) if(reads[name])last[name]=now
    expect(reads.queue || reads.schedules).toBe(false)
  }
  expect(requests).toBe(19)
  expect(pollDue(65000,last,false,true)).toBe(false)
  expect(pollDue(90000,last,false,true)).toBe(true)
})

it('运行、排队和接管时保留心跳，结束时立即读取最近记录',()=>{
  const last={active:10000,accounts:10000,history:10000,diagnostics:10000,schedules:10000}
  expect(pollDue(12500,last,true,true)).toBe(true)
  expect(dashboardReads('overview',12500,last,true,false)).toEqual({
    accounts:true,diagnostics:true,queue:true,schedules:false,history:false,
  })
  expect(Object.values(dashboardReads('accounts',12500,last,false,true)).every(Boolean)).toBe(true)
  expect(dashboardReads('queue',15000,last,false,false).queue).toBe(true)
  expect(dashboardReads('schedules',25000,last,false,false).schedules).toBe(true)
  expect(dashboardReads('routine',60000,last,false,false).history).toBe(false)
})
