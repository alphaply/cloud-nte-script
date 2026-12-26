import { describe, expect, it } from 'vitest'
import { setup } from '@css-render/vue3-ssr'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { filterModules, frequencyHint } from '../../moduleFrequency'
import { moduleIcon } from '../../moduleIcons'
import { newModuleParams } from '../../plans'
import { moduleSummary } from '../../weekPlan'
import TracklessRealmEditor from './TracklessRealmEditor.vue'
import RealmRunReceipt from './RealmRunReceipt.vue'
import {
  changeBuffMode, changeRoute, changeTeamMode, confirmSupplies, describeRealm, displaySlots, hasSupplyPreference, movePriority, namesAsOptions, newRealmSettings,
  openLanes, realmIssues, realmModeControls, updateRoster,
} from './settings'

describe('轨外之境独立模块', () => {
  it('原队未知槽显示通用轮转，不能把占位符当角色选回自定义队伍',()=>{
    const team = ['真红','未知槽位2·up','明音凛','伊洛伊']
    expect(displaySlots(team.join('、'))).toBe('真红、2 号位（通用轮转）、明音凛、伊洛伊')
    expect(namesAsOptions(team).map(option=>option.value)).toEqual(['真红','明音凛','伊洛伊'])
  })
  it('回执区分结算与最后采样、保留印鉴与本次成绩、跳过补给与已有装备', async () => {
    const props = { details: {
      buff_mode: 'skip' as const,
      completed_stations: [{station:7, stars:3}, {station:8, stars:3}],
      attempts: [{station:8, attempt:1, stars:2, retained:3, seconds_left:289}],
      lane_results: [
        {station:8, attempt:1, lane:'up' as const, members:['甲'], waves:1, seconds_left:413, elapsed:260, supply_slot:'empty'},
        {station:8, attempt:1, lane:'down' as const, members:['乙'], waves:1, seconds_left:295, elapsed:150, supply_slot:'occupied'},
      ],
    } }
    const html = await renderToString(createSSRApp({render:()=>h(RealmRunReceipt, props)}))
    for (const text of ['第 8 站 · 票面 3/3', '本次 2/3 · 保留 3/3', '结算剩余 04:49', '最后读到剩余 295 秒', '空补给位', '已装备补给']) {
      expect(html).toContain(text)
    }
  })
  it('终点站逐行显示本次计时、剩余和实际保留记录，重复战败可区分', async () => {
    const details = {
      attempts: [{station:12, attempt:1, defeated_lane:'middle' as const}, {station:12, attempt:1, defeated_lane:'down' as const}],
      lane_results: [{station:12, attempt:1, lane:'up' as const, members:['甲'], waves:1, seconds_left:223,
        elapsed:110.9, stars:3, record_seconds:77, original_seconds:37, retained_seconds:37}],
    }
    const html = await renderToString(createSSRApp({render:()=>h(RealmRunReceipt, {details})}))
    for (const text of ['分路 3/3 · 本次 01:17','结算剩余 03:43','原记录 00:37 · 保留 00:37', '中行未通关','下行未通关']) {
      expect(html).toContain(text)
    }
    expect(html).not.toContain('最后读到剩余')
  })
  it('只在按需出现，周计划显示路线、起点、限额与停止点', () => {
    const definition = {kind:'trackless_realm',name:'轨外之境',fields:['trackless_realm']}
    expect(filterModules([definition],'optional','')).toContain(definition)
    expect(filterModules([definition],'daily','')).toEqual([])
    expect(frequencyHint(definition.kind,'optional')).toContain('默认沿用原队、不加 Buff')
    expect(frequencyHint(definition.kind,'optional')).not.toContain('默认只读预演')
    expect(moduleIcon(definition.kind).tone).toBe('teal')
    const params = newModuleParams(definition.kind)
    expect(moduleSummary({id:'a',kind:definition.kind,enabled:true,params}))
      .toBe('特别路线（限时） · 最低未满星 · 最多 12 站 · 每站最多 1 次 · 沿用原队 · 不加 Buff · 60 分钟')
    expect(describeRealm({route:'limited',start:{mode:'station',station:12},stop_after:'station'}))
      .toContain('特别路线（限时） · 第 12 站起 · 打完一站安全停')
    expect(describeRealm({stop_after:'route',max_stations:3})).toContain('最多 3 站')
  })

  it('默认连续挑战未满星，未授权消费、换装、领奖或满星重测', () => {
    const config = newRealmSettings()
    expect(config).toMatchObject({route:'limited',stop_after:'route',max_stations:12,max_attempts:1,
      team_mode:'game',buff_mode:'skip',prefer_owned:true})
    expect(config.policy).toEqual({feather_budget:0,exchange:false,allow_replace:false,
      claim:false,extra_retries_per_lane:0})
    expect(config).not.toHaveProperty("retest_full_star")
    expect(config.lanes.up.team.members).toEqual([null,null,null,null])
    expect(config.lanes.up.buff.mode).toBe('keep')
    expect(realmIssues(config)).toEqual([])
  })

  it('切换路线或停用补给会清空确认和预算，重新启用仍需授权', () => {
    const permission={allow_replace:true, exchange:true, feather_budget:100}
    const off={allow_replace:false, exchange:false, feather_budget:0}
    const config=newRealmSettings({policy:permission, buff_mode:'preferences',
      lanes:{up:{buff:{mode:'specific', selected:'轨外谐音-攻击力'}}}})
    const picker=realmModeControls()
    picker.buffSource(config,'skip')
    expect(config.policy).toMatchObject(off)
    picker.buffSource(config,'preferences')
    expect(config.policy).toMatchObject(off)
    Object.assign(config.policy,permission)
    changeRoute(config,'permanent')
    expect(config.policy).toMatchObject(off)
    expect(config.lanes.up.buff.selected).toBe('轨外谐音-攻击力')
  })

  it('切换行数保留中行的预设和补给，切换常驻时收紧站号', () => {
    const config = newRealmSettings({route:'limited',max_stations:12,start:{mode:'station',station:12},
      lanes:{middle:{team:{mode:'preset',preset:3},buff:{mode:'specific',selected:'核心锚定'}}}})
    const copy = newRealmSettings(config)
    expect(openLanes(1)).toEqual(['up'])
    expect(openLanes(2)).toEqual(['up','down'])
    expect(openLanes(3)).toEqual(['up','middle','down'])
    changeRoute(copy,'permanent')
    expect(copy.start.station).toBe(10)
    expect(copy.max_stations).toBe(10)
    expect(copy.lanes.middle.team.preset).toBe(3)
    expect(copy.lanes.middle.buff.selected).toBe('核心锚定')
    copy.lanes.middle.team.preset=4
    expect(config.lanes.middle.team.preset).toBe(3)
  })

  it('四槽、主输出、跨行冲突与不兼容字段在编辑时可见', () => {
    const config = newRealmSettings({team_mode:'custom'})
    const team = config.lanes.up.team
    changeTeamMode(team,'manual')
    expect(realmIssues(config)[0]).toContain('选满四人')
    team.members=['明音','黑羽','安魂曲','伊洛伊']
    config.lanes.down.team.members[2]='明音凛'
    expect(realmIssues(config)[0]).toContain('下行与上行角色冲突')
    team.preferred_main_dps='其他角色'
    expect(realmIssues(config)[0]).toContain('主输出必须属于本队')
    changeTeamMode(team,'auto')
    expect(team.members[3]).toBe('伊洛伊')
    changeTeamMode(team,'preset')
    expect(team.members).toEqual([null,null,null,null])
    expect(team.preset).toBe(1)
    changeTeamMode(team,'keep')
    expect(team.preset).toBeNull()
    expect(realmIssues(config)).toEqual([])
  })

  it('支持拖动或按键移动优先项，并校验禁用冲突', () => {
    const config = newRealmSettings()
    const buff = config.lanes.up.buff
    changeBuffMode(buff,'priority')
    expect(hasSupplyPreference(config)).toBe(false)
    expect(realmIssues(config)[0]).toContain('添加补给优先项')
    buff.order=['顷刻裁决','核心锚定','零点重启']
    expect(hasSupplyPreference(config)).toBe(true)
    movePriority(buff,0,2)
    movePriority(buff,0,-1)
    expect(buff.order).toEqual(['核心锚定','零点重启','顷刻裁决'])
    buff.exclude=['零点重启']
    expect(realmIssues(config)[0]).toContain('禁用')
    changeBuffMode(buff,'specific')
    expect(buff.order).toEqual([])
    expect(hasSupplyPreference(config)).toBe(false)
    expect(realmIssues(config)[0]).toContain('指定一个补给')
  })

  it('取消未填完的自定义项可使用原队，重新编辑会恢复未完成内容', () => {
    const config = newRealmSettings({team_mode:'custom',buff_mode:'preferences',
      lanes:{up:{team:{mode:'manual',members:['甲',null,null,null]},buff:{mode:'specific'}},
        middle:{team:{mode:'preset',preset:3},buff:{mode:'specific',selected:'核心锚定'}}}})
    updateRoster(config,['明音凛','明音'])
    const picker = realmModeControls()
    expect(realmIssues(config)).toHaveLength(3)
    picker.teamSource(config,'game')
    expect(realmIssues(config)).toEqual(['上行请指定一个补给。'])
    picker.buffSource(config,'skip')
    expect(realmIssues(config)).toEqual([])
    const stored = newRealmSettings(config)
    expect(stored.lanes.middle).toMatchObject({team:{preset:3},buff:{selected:'核心锚定'}})
    picker.teamSource(config,'custom')
    picker.buffSource(config,'preferences')
    expect(realmIssues(config)).toHaveLength(3)
    expect(config.lanes.up.team.members[0]).toBe('甲')
    picker.teamSource(stored,'custom')
    expect(stored.lanes.up.team.members[0]).toBeNull()
    expect(realmIssues(stored)).toEqual([])
  })

  it('保留已配置练度和不可出战标记', () => {
    const config = newRealmSettings()
    updateRoster(config,['明音凛','安魂曲'])
    config.team_pool.roster[0].level=80
    config.team_pool.roster[0].available=false
    updateRoster(config,['黑羽','明音凛'])
    expect(config.team_pool.roster[1]).toMatchObject({level:80,available:false})
    expect(config.team_pool.roster[0].name).toBe('黑羽')
  })

  it('拒绝超限站号、预算和角色池里的重复别名', () => {
    const config = newRealmSettings({route:'permanent',team_mode:'custom',start:{mode:'station',station:11},policy:{feather_budget:601}})
    updateRoster(config,['明音凛','明音','未知槽位2'])
    config.team_pool.roster[0].level = 101
    config.lanes.up.team.prefer = ['Ａ','a']
    const issues = realmIssues(config).join('')
    expect(issues).toContain('起始站号')
    expect(issues).toContain('幽翎羽预算')
    expect(issues).toContain('重复角色或别名')
    expect(issues).toContain('角色等级')
    expect(issues).toContain('优先角色')
    expect(issues).toContain('未知槽位')
  })


  it('旧计划保留每路配置，直用原队和跳过补给时不丢自定义选择', () => {
    const saved = newRealmSettings({
      route:'permanent', lanes:{up:{team:{mode:'preset',preset:4},buff:{mode:'specific',selected:'核心锚定'}}},
      policy:{extra_retries_per_lane:3},
    })
    expect(saved).toMatchObject({route:'permanent',team_mode:'custom',buff_mode:'preferences',max_attempts:2})
    saved.team_mode='game'
    saved.buff_mode='skip'
    const next = newRealmSettings(JSON.parse(JSON.stringify(saved)))
    expect(next).toEqual(saved)
    expect(next.lanes.up.team.preset).toBe(4)
    expect(next.lanes.up.buff.selected).toBe('核心锚定')
    expect(realmIssues(next)).toEqual([])
  })

  it('限定每站一次或两次，核对隐藏的跨路锁定不会改变原队',()=>{
    const config = newRealmSettings({lanes:{
      up:{team:{members:['明音',null,null,null]}},down:{team:{preferred_main_dps:'明音凛'}},
    }})
    expect(realmIssues(config)[0]).toContain('下行与上行角色冲突')
    config.team_mode='game'
    expect(realmIssues(config)).toEqual([])
    for (const n of [0,1.5,3]) {
      config.max_attempts=n
      expect(realmIssues(config)[0]).toContain('每站')
    }
  })

  it('自定义和偏好模式显示四槽、主输出、连打与跳过规则', async()=>{
    const modelValue = newRealmSettings({stop_after:'route',max_attempts:2,team_mode:'custom',buff_mode:'preferences',
      lanes:{up:{team:{mode:'manual',members:['甲','乙','丙','丁']},buff:{mode:'smart'}}}})
    const app = createSSRApp({render:()=>h(TracklessRealmEditor, {modelValue})})
    setup(app)
    const html = await renderToString(app)
    expect(html).not.toContain('允许消耗幽翎羽兑换')
    expect(html).toContain('本轮幽翎羽上限')
    for (const word of ['每站最多尝试','仍未满星就记为「跳过」','指定主输出','优先使用已拥有的补给','已核实预设','4 号位','连打上限','只有印鉴增加才保存','确认使用所选补给','0/3、1/3、2/3']) {
      expect(html).toContain(word)
    }
  })

  it('恢复已确认的补给上限，并保留旧配置明确关闭的兑换权限',()=>{
    const policy = {feather_budget:100,allow_replace:true}
    expect(newRealmSettings({policy}).policy.exchange).toBe(true)
    expect(newRealmSettings({policy:{...policy,exchange:false}}).policy.exchange).toBe(false)
    expect(newRealmSettings({policy:{...policy,allow_replace:false}}).policy.exchange).toBe(false)
    expect(newRealmSettings({policy:{...policy,feather_budget:0}}).policy.exchange).toBe(false)
  })

  it('确认一次即可按上限兑换，零预算只用已拥有的补给',()=>{
    const config = newRealmSettings({buff_mode:'preferences',lanes:{up:{buff:{mode:'specific',selected:'轨外谐音-暴击率'}}}})
    confirmSupplies(config,true)
    expect(config.policy).toMatchObject({allow_replace:true,exchange:false})
    config.policy.feather_budget=100
    confirmSupplies(config,true)
    expect(config.policy).toMatchObject({allow_replace:true,exchange:true})
    confirmSupplies(config,false)
    expect(config.policy).toMatchObject({allow_replace:false,exchange:false,feather_budget:100})
  })

  it('默认界面显示原队与跳过补给，不展示多重授权', async()=>{
    const app = createSSRApp({render:()=>h(TracklessRealmEditor, {modelValue:newRealmSettings()})})
    setup(app)
    const html = await renderToString(app)
    expect(html).toContain('本次预览跳过，配置保留')
    expect(html).not.toContain('消费与领奖授权')
    expect(html).toContain('通用轮转')
    expect(html).not.toContain('幽翎羽上限')
    expect(html).not.toContain('<details open')
    expect(html).toContain('沿用游戏内已配好的队伍')
    expect(html).toContain('WebUI 自定义配队')
    expect(html).toContain('不加 Buff · 跳过补给站')
    expect(html).toContain('按偏好选 Buff')
    expect(html).not.toContain('指定主输出')
    expect(html).toContain('每站最多尝试')
    expect(html).toContain('跳过 3/3')
    expect(html).not.toContain('重测')
    expect(html).toContain('跨路预览')
    expect(html).toContain('异境共鸣只读')
  })
})
