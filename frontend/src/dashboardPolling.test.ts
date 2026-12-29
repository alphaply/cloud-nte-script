import { expect, it, vi } from 'vitest'
import { dashboardReads, engineStatus, pollDue, type UpdatedAt } from './dashboardPolling'
import { readApi } from './api'

it('区分未启动、调度延迟和请求失败，不在队列卡住时显示在线', () => {
  const online = { scheduler_enabled: true, scheduler_running: true, scheduler_lag_seconds: .5 }
  expect(engineStatus(online, false)).toBe('执行引擎在线')
  expect(engineStatus(online, true)).toBe('执行状态读取失败')
  expect(engineStatus({ ...online, scheduler_enabled: false }, false)).toBe('任务调度已关闭')
  expect(engineStatus({ ...online, scheduler_running: false }, false)).toBe('任务调度未启动')
  expect(engineStatus({ ...online, scheduler_lag_seconds: 12 }, false)).toBe('任务调度延迟')
})

it('日志读取在响应体停滞时也能超时，并可立即重试', async () => {
  vi.useFakeTimers()
  const fetch = vi.fn().mockImplementationOnce((_, init) => ({
    ok: true,
    json: () => new Promise((_, reject) => init.signal.addEventListener('abort', reject)),
  })).mockResolvedValueOnce({ ok: true, json: async () => ({ items: [] }) })
  vi.stubGlobal('fetch', fetch)
  try {
    const path = '/runs/test/event-page'
    const pending = expect(readApi(path)).rejects.toThrow('读取超时')
    await vi.advanceTimersByTimeAsync(10000)
    await pending
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(await readApi(path)).toEqual({ items: [] })
    expect(vi.getTimerCount()).toBe(0)
  } finally {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  }
})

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
