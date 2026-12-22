import { afterEach, describe, expect, it, vi } from 'vitest'
import { characterGuide } from './guides'
import {
  editablePack, fetchCatalog, localTeams, parseCatalog, planProfiles, teamPack, type Pack, type Profile,
} from './profileStrategies'
import snapshot from './strategyCatalog.json'

const profile = (character:string, seconds=8) => ({
  character, field_seconds:seconds, skill_order:['q','e'], role:'main_dps', priority:50,
  burst_seconds:12, repeat_e_during_burst:true, enhanced_e_after_q:false,
  ultimate_lock_seconds:20, cooldown_recheck_seconds:4, e_settle_seconds:0.8, q_settle_seconds:1.5,
  e_hold_seconds:0.1, q_hold_seconds:0.1, mechanics:{},
} satisfies Profile)
const builtins:Pack = {
  version:snapshot.builtin, profiles:['伊洛伊','黑羽','明音凛','安魂曲'].map(name=>profile(name)),
}
const current:Pack={version:'my-settings', profiles:[profile('黑羽',9),profile('薄荷')]}
const file:Pack={version:'incoming', profiles:[profile('黑羽',6),profile('明音凛')]}
afterEach(()=>vi.unstubAllGlobals())

describe('配队与本地草稿',()=>{
  it('内置参数不随预览变化，主输出方案只调整另一位角色',()=>{
    const teams=localTeams(builtins)
    expect(teamPack(teams[0],builtins).profiles).toEqual(builtins.profiles)
    const first=teamPack(teams.find(t=>t.id==='mingyinlin')!,builtins)
    expect(first.profiles[3]).toMatchObject({role:'sub_dps',field_seconds:4})
    expect(first.profiles.slice(0,3)).toEqual(builtins.profiles.slice(0,3))
    const second=teamPack(teams.find(t=>t.id==='anhunqu')!,builtins)
    expect(second.profiles[2]).toMatchObject({role:'sub_dps',field_seconds:4,burst_seconds:0,repeat_e_during_burst:false})
    expect(builtins.profiles[2].burst_seconds).toBe(12)
  })
  it('只追加勾选的角色，保留档案版本、原有顺序和同名参数，可预览和替换',()=>{
    const result=planProfiles(current,file,['明音凛'],false)
    expect(result.pack).toEqual({version:current.version,profiles:[...current.profiles,file.profiles[1]]})
    expect(result.changed).toBe(1)
    expect(result.rows[0].diff).toEqual([{label:'普通驻场',before:'9 秒',after:'6 秒'}])
    expect(planProfiles(result.pack,file,['明音凛'],false).dirty).toBe(false)
    expect(planProfiles(current,file,['黑羽'],false).pack.profiles).toEqual([file.profiles[0],current.profiles[1]])
    expect(current.profiles[0].field_seconds).toBe(9)
  })
  it('仅整份恢复会显示移除项并切换版本，空档案也能恢复',()=>{
    expect(planProfiles(current,file,[],true)).toMatchObject({pack:file,removed:['薄荷'],dirty:true})
    const empty={version:'empty',profiles:[]}
    expect(planProfiles(current,empty,[],false).pack).toEqual(current)
    expect(planProfiles(current,empty,[],true).removed).toEqual(['黑羽','薄荷'])
  })
  it('合并超过一百人或超过备份体积时阻止应用',()=>{
    const many={version:'v',profiles:Array.from({length:100},(_,i)=>profile(String(i)))}
    expect(planProfiles(many,file,['黑羽'],false).error).toContain('100')
    const large={version:'v',profiles:[profile('n'.repeat(131072))]}
    expect(planProfiles(current,large,[large.profiles[0].character],false).error).toContain('128 KiB')
  })
  it('仅为已知角色生成固定地址，未知输入不会进入外部链接',()=>{
    expect(characterGuide('明音')).toBe(characterGuide('明音凛'))
    expect(characterGuide('黑羽')).toBe('https://alphaply.github.io/cloud-nte-docs/strategies/heiyu.html')
    expect(characterGuide('x?account=123')).toBeUndefined()
  })
})

describe('文档站目录',()=>{
  it('拒绝错误格式、版本、未知角色、特殊机制和脚本字段',()=>{
    const template=snapshot.teams[0]
    for(const input of [
      {...snapshot,builtin:'other'},{...snapshot,schema:2},{...snapshot,teams:[template,template]},
      ...[{'新角色':{}},{'黑羽':{mechanics:{}}},{'明音凛':{script:'js'}},{'伊洛伊':{skill_order:['q','q']}},
        {'黑羽':{character:'x'}},{'明音凛':{burst_seconds:-1}}].map(changes=>({...snapshot,teams:[{...template,changes}]})),
    ]) expect(()=>parseCatalog(input,builtins)).toThrow()
  })
  it('从助手后端读取 v2 档案，不受旧版教学包版本限制，也不把元数据写入账号覆盖',async()=>{
    const catalog={version:'v2-33',source:'remote',profiles:[{...profile('新角色'),role:'buffer',element:'光',jump_attack:true}]}
    const get=vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(catalog)))
    vi.stubGlobal('fetch',get)
    const loaded=await fetchCatalog()
    expect(get).toHaveBeenCalledWith('/api/v1/catalog/profiles',expect.objectContaining({credentials:'same-origin'}))
    expect(editablePack(loaded)).toEqual({version:'v2-33',profiles:[{...profile('新角色'),role:'support'}]})
    expect(characterGuide('新角色',new Map([['新角色','strategies/new.html']]))).toContain('/strategies/new.html')
    expect(characterGuide('新角色',new Map([['新角色','//unsafe.com']]))).toBeUndefined()
  })
})
