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
  openLanes, realmIssues, updateRoster,
} from './settings'

describe('轨外之境独立模块', () => {
  it('只在按需出现，周计划显示路线、起点、限额与停止点', () => {
    const definition = {kind:'trackless_realm',name:'轨外之境',fields:['trackless_realm']}
    expect(filterModules([definition],'optional','')).toContain(definition)
    expect(filterModules([definition],'daily','')).toEqual([])
    expect(moduleIcon(definition.kind).tone).toBe('teal')
    const params = newModuleParams(definition.kind)
    expect(moduleSummary({id:'a',kind:definition.kind,enabled:true,params}))
      .toBe('常驻路线 · 最低未满星 · 仅预演核对 · 20 分钟')
    expect(describeRealm({route:'limited',start:{mode:'station',station:12},stop_after:'station'}))
      .toContain('限时路线 · 第 12 站起 · 打完一站安全停')
    expect(describeRealm({stop_after:'route',max_stations:3})).toContain('最多 3 站')
  })

  it('默认无消费、无换装、无成绩覆盖、无领奖', () => {
    const config = newRealmSettings()
    expect(config.stop_after).toBe('preview')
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
    const config = newRealmSettings()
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
    const config = newRealmSettings({start:{mode:'station',station:11},policy:{feather_budget:601}})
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


  it('默认界面显示安全提示并折叠高危授权', async()=>{
    const app = createSSRApp({render:()=>h(TracklessRealmEditor, {modelValue:newRealmSettings()})})
    setup(app)
    const html = await renderToString(app)
    expect(html).toContain('本次预览跳过，配置保留')
    expect(html).toContain('消费与成绩授权 · 全部关闭')
    expect(html).not.toContain('<details open')
    expect(html).toContain('跨路预览')
    expect(html).toContain('异境共鸣只读')
  })
})
