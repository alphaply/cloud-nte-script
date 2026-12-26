import { describe, expect, it } from 'vitest'
import { setup } from '@css-render/vue3-ssr'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { filterModules } from '../../moduleFrequency'
import { moduleIcon } from '../../moduleIcons'
import { newModuleParams } from '../../plans'
import { moduleSummary } from '../../weekPlan'
import TracklessRealmEditor from './TracklessRealmEditor.vue'
import {
  changeBuffMode, changeRoute, changeTeamMode, describeRealm, movePriority, newRealmSettings,
  openLanes, realmIssues, realmModeControls, updateRoster,
} from './settings'

describe('轨外之境独立模块', () => {
  it('只在按需出现，周计划显示路线、起点、限额与停止点', () => {
    const definition = {kind:'trackless_realm',name:'轨外之境',fields:['trackless_realm']}
    expect(filterModules([definition],'optional','')).toContain(definition)
    expect(filterModules([definition],'daily','')).toEqual([])
    expect(moduleIcon(definition.kind).tone).toBe('teal')
    const params = newModuleParams(definition.kind)
    expect(moduleSummary({id:'a',kind:definition.kind,enabled:true,params}))
      .toBe('特别路线（限时） · 最低未满星 · 仅预演核对 · 沿用原队 · 不加 Buff · 20 分钟')
    expect(describeRealm({route:'limited',start:{mode:'station',station:12},stop_after:'station'}))
      .toContain('特别路线（限时） · 第 12 站起 · 打完一站安全停')
    expect(describeRealm({stop_after:'route',max_stations:3})).toContain('最多 3 站')
  })

  it('默认无消费、无换装、无成绩覆盖、无领奖', () => {
    const config = newRealmSettings()
    expect(config).toMatchObject({route:'limited',stop_after:'preview',max_attempts:1,
      team_mode:'game',buff_mode:'skip',prefer_owned:true})
    expect(config.policy).toEqual({feather_budget:0,exchange:false,allow_replace:false,
      allow_record_overwrite:false,claim:false,extra_retries_per_lane:0})
    expect(config.lanes.up.team.members).toEqual([null,null,null,null])
    expect(config.lanes.up.buff.mode).toBe('keep')
    expect(realmIssues(config)).toEqual([])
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
    expect(realmIssues(config)[0]).toContain('添加补给优先项')
    buff.order=['顷刻裁决','核心锚定','零点重启']
    movePriority(buff,0,2)
    movePriority(buff,0,-1)
    expect(buff.order).toEqual(['核心锚定','零点重启','顷刻裁决'])
    buff.exclude=['零点重启']
    expect(realmIssues(config)[0]).toContain('禁用')
    changeBuffMode(buff,'specific')
    expect(buff.order).toEqual([])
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
    for (const word of ['每站最多尝试','仍未满星就记为「跳过」','指定主输出','优先使用已拥有的补给','已核实预设','4 号位','连打上限','允许重打未满星站']) {
      expect(html).toContain(word)
    }
  })

  it('默认界面显示安全提示并折叠高危授权', async()=>{
    const app = createSSRApp({render:()=>h(TracklessRealmEditor, {modelValue:newRealmSettings()})})
    setup(app)
    const html = await renderToString(app)
    expect(html).toContain('本次预览跳过，配置保留')
    expect(html).toContain('消费与成绩授权 · 全部关闭')
    expect(html).not.toContain('<details open')
    expect(html).toContain('沿用游戏内已配好的队伍')
    expect(html).toContain('WebUI 自定义配队')
    expect(html).toContain('不加 Buff · 跳过补给站')
    expect(html).toContain('按偏好选 Buff')
    expect(html).not.toContain('指定主输出')
    expect(html).not.toContain('每站最多尝试')
    expect(html).toContain('跨路预览')
    expect(html).toContain('异境共鸣只读')
  })
})
