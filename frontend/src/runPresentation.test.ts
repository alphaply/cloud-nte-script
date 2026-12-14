import { describe, expect, it } from 'vitest'
import type { RunEvent } from './api'
import { collectCombatReports, diagnosticEvent, durationLabel, eventContext, eventHeadline, giftReceipts, loadRunEvents, mergeRunEvents, runtimeMetrics } from './runPresentation'

function event(id:number, message='运行指标', details:Record<string,unknown>={}, level='info'): RunEvent {
  return {id,run_id:'test',created_at:id,level,message,details}
}
const combat={elapsed_seconds:35.5,attack_clicks:24,skill_inputs:8,performance:{hud_frames:130,capture_ms:{p95:20}}}

describe('run presentation',()=>{
  it('groups confirmed gifts by character and excludes uncertain sends',()=>{
    expect(giftReceipts([
      {character:'早雾', count:2, verified:true},
      {character:'浔', count:1},
      {character:'早雾', count:1, verified:true},
    ])).toEqual([{character:'早雾',count:3}])
  })
  it('summarizes a blocked waypoint and keeps the entire driving trace in diagnostics',()=>{
    const samples=Array.from({length:250},(_,i)=>event(i+1,'营内 17.5，车位 0.454,0.645，车头 116°'))
    const blocked=event(252,'巡场受阻',{details:{leg_index:17,waypoint_index:5,position:[.454025,.644938],target:[.479,.651]}},'error')
    const stop=event(251,'示范停点 15.12，停稳等 6 秒')
    const logs=mergeRunEvents(samples,[stop,blocked])
    expect(logs.filter(diagnosticEvent)).toHaveLength(250)
    expect(logs.filter(e=>!diagnosticEvent(e))).toEqual([stop,blocked])
    expect(eventContext(blocked)).toBe('第 17 段 · 第 5 个路点 · 车位 (0.454, 0.645)')
    expect(eventContext(stop)).toBe('')
    expect(eventContext(event(256,'页面未确认',{code:'game_page_not_recognized',details:{expected_text:'废弃演训场'}},'error'))).toBe('待确认「废弃演训场」')
    const leg=event(253,'巡场 12/17 已到中央南入口，用时 23.2 秒，驾驶操作 61 次，途中大地图复核 0 次')
    expect(eventHeadline(leg)).toBe('巡场 12/17 · 中央南入口 · 23.2 秒')
    expect(diagnosticEvent(event(254,'上坡，车位 0.177,1.389，车头 42°，目标 31°，仪表 59'))).toBe(true)
    expect(diagnosticEvent(event(255,'门口首次停车实测 0.5247,1.0000，车头 353.9°'))).toBe(false)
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
  it('filters out blank combat input logs from timeline history',()=>{
    const blank=event(1,'',{},'info'), valid=event(2,'锄地实收：甲硬币 × 48',{},'info')
    expect(mergeRunEvents([blank,valid],[])).toEqual([valid])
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
