import { defaultTimeoutMinutes } from './protection'
import type { Routine } from './api'
import { newAuctionSettings } from './auction'
import { newRealmSettings } from './modules/trackless_realm/settings'

export type ModuleInstance = { id:string; kind:string; enabled:boolean; weekdays?:number[]; params:Record<string,any> }
export type PlanTiming = { id:string; cron:string; timezone:string; enabled:boolean }
export type Plan = { inherit_advanced?:boolean; inherit_timeout?:boolean; id?:string; account_id?:string; revision?:number; expected_revision?:number; is_default?:boolean; version:2; name:string; enabled:boolean; timeout_seconds?:number; defaults:Routine; modules:ModuleInstance[]; timings:PlanTiming[] }
export type ModuleDefinition = {kind:string;name:string;fields:string[];expires_at?:string|null;available?:boolean;notice?:string;requirement?:string;help?:{summary:string;description:string}}
export type ModuleCatalog = { modules:ModuleDefinition[]; defaults:Routine }
export const cloneData = <T>(value:T):T => JSON.parse(JSON.stringify(value))
export function newModuleParams(kind: string, defaults: ModuleInstance['params'] = {}) {
  const params = cloneData(defaults)
  if (kind === 'auction') params.auction = newAuctionSettings(params.auction)
  if (kind === 'trackless_realm') params.trackless_realm = newRealmSettings(params.trackless_realm)
  if (kind === 'volleyball') params.volleyball = { ...params.volleyball, mode: 'weekly', weekly_matches: null }
  return params
}
export const instanceId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte=>byte.toString(16).padStart(2,'0')).join('')
export function hydratePlan(plan:Plan,catalog:ModuleCatalog):Plan {
  const next=cloneData(plan)
  next.timeout_seconds??=defaultTimeoutMinutes*60
  next.modules=next.modules.map(module=>{
    const fields=catalog.modules.find(item=>item.kind===module.kind)?.fields||[]
    const params = Object.fromEntries(fields.map(key=>{
      const value=key in module.params ? module.params[key] : (next.defaults as any)[key]??(catalog.defaults as any)[key]
      return [key,cloneData(value)]
    }))
    if (module.kind === 'trackless_realm') params.trackless_realm = newRealmSettings(params.trackless_realm)
    return {...module,params}
  })
  return next
}
export function planBody(plan:Plan) {
  return {version:2,inherit_advanced:plan.inherit_advanced,inherit_timeout:plan.inherit_timeout,name:plan.name,enabled:plan.enabled,timeout_seconds:plan.timeout_seconds??defaultTimeoutMinutes*60,defaults:plan.defaults,modules:plan.modules,timings:plan.timings,expected_revision:plan.revision??null}
}
export function clonePlan(plan:Plan):Plan {
  const next=cloneData(plan)
  delete next.id;delete next.account_id;delete next.revision;delete next.expected_revision;delete next.is_default
  next.name+='（副本）'
  next.modules.forEach(m=>m.id=instanceId())
  next.timings.forEach(t=>{t.id=instanceId();t.enabled=false})
  return next
}
