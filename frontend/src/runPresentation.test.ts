import { describe, expect, it } from 'vitest'
import type { RunEvent } from './api'
import { collectCombatReports, diagnosticEvent, durationLabel, heistTotals, loadRunEvents, mergeRunEvents, runtimeMetrics } from './runPresentation'

function event(id:number, message='运行指标', details:Record<string,unknown>={}, level='info'): RunEvent {
  return {id,run_id:'test',created_at:id,level,message,details}
}
const combat={elapsed_seconds:35.5,attack_clicks:24,skill_inputs:8,performance:{hud_frames:130,capture_ms:{p95:20}}}

describe('run presentation',()=>{
  it('totals only settled heist payouts and uses the real first-hour cutoff',()=>{
    const rounds=[
      {reward_source:'settlement',settled_at:1040,heist_cash:1000,heist_coins:5},
      {reward_source:'preview',settled_at:1050,heist_cash:99999,heist_coins:99999},
      {reward_source:'settlement',settled_at:4599.9,heist_cash:250,heist_coins:null},
      {reward_source:'settlement',settled_at:4600,heist_cash:200,heist_coins:0},
    ]
    const total=heistTotals({rounds,started_at:1000,elapsed_seconds:3900})
    expect(total.cleared).toBe(3)
    expect(total.cash.total).toBe(1450)
    expect(total.firstHour).toEqual({
      cleared:2, cash:{total:1250,unread:0,read:2}, coins:{total:5,unread:1,read:1},
    })
    expect(heistTotals({rounds,started_at:1000,elapsed_seconds:3599}).firstHour).toBeNull()
    expect(heistTotals({rounds:[{reward_source:'settlement'}],started_at:1000,elapsed_seconds:3900}).firstHour).toBeNull()
  })
  it('shows milestones even when a run produced more than 500 OCR samples',async()=>{
    const events=[event(1,'开始：体力'),...Array.from({length:598},(_,i)=>event(i+2,'运行指标',{ocr_ms:i})),event(600,'体力失败',{},'error')]
    let loaded:RunEvent[]=[]
    const cursors:number[]=[]
    const after=await loadRunEvents(async cursor=>{cursors.push(cursor);return events.filter(item=>item.id>cursor).slice(0,500)},()=>true,batch=>{loaded=mergeRunEvents(loaded,batch)})
    expect(cursors).toEqual([0,500]);expect(after).toBe(600)
    expect(loaded.filter(item=>!diagnosticEvent(item)).map(item=>item.id)).toEqual([1,600])
    expect(loaded.filter(diagnosticEvent)).toHaveLength(200)
    expect(runtimeMetrics({},loaded)?.latest.ocr_ms).toBe(597)
  })
  it('does not attach a previous run response after the detail selection changed',async()=>{
    let current=true,updated=false
    const cursor=await loadRunEvents(async()=>{current=false;return [event(1)]},()=>current,()=>{updated=true})
    expect(cursor).toBeNull();expect(updated).toBe(false)
  })
  it('keeps warnings visible and preserves milestones when SSE repeats an event',()=>{
    const warning=event(1,'运行指标',{},'warning'), phase=event(2,'进入周本',{task_phase:{phase:'entering'}})
    expect(diagnosticEvent(warning)).toBe(false)
    expect(mergeRunEvents([warning,phase],[phase])).toEqual([warning,phase])
  })
  it('displays a battle event before terminal worker results, and keeps it after failure',()=>{
    const summary=event(5,'战斗统计',{combat_summary:combat})
    expect(collectCombatReports({},[summary])).toEqual([{name:'战斗记录',combat}])
    expect(collectCombatReports({code:'worker_exit',combat_reports:[{event_id:5,combat}]},[summary])).toHaveLength(1)
  })
  it('deduplicates a returned claim and its event while keeping two actual identical rounds',()=>{
    const events=[event(5,'统计',{combat_summary:combat}),event(7,'统计',{combat_summary:combat})]
    const result={steps:[{name:'体力',details:{claims:[{target_name:'副本',combat}]}}]}
    expect(collectCombatReports(result,events)).toHaveLength(2)
    expect(collectCombatReports({...result,details:{claims:[{target_name:'副本',combat}]}},events)).toHaveLength(2)
    expect(collectCombatReports({combat,details:{combat}},[])).toHaveLength(1)
  })
  it('reads durable metrics when event retention removed individual logs',()=>{
    const metrics={sample_count:600,latest:{ocr_ms:42},summary:{ocr_ms:{count:600,mean:45,max:90}}}
    expect(runtimeMetrics({runtime_metrics:metrics},[])).toEqual(metrics)
    expect(durationLabel(125)).toBe('2 分 5 秒');expect(durationLabel(undefined)).toBe('—')
  })
})
