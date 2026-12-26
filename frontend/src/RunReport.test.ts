import { expect, it } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import RunReport from './RunReport.vue'

it('shows the maintenance notice before the raw data when no module started', async () => {
  const result = {
    status: 'failed', code: 'server_maintenance', steps: [],
    message: '服务器维护中，预计11点开启！',
  }
  const html = await renderToString(h(RunReport, { runId: 'maintenance', result }))
  expect(html.split('<details')[0]).toContain(result.message)
})

it('显示清体力结算和回满时间',async()=>{
  const result={stamina_summary:{spent:120,value:159,capacity:360,full_at:'2026-12-18T21:30:00+08:00',recovery_seconds:72360}}
  const html=await renderToString(h(RunReport,{runId:'farm',result}))
  expect(html).toContain('消耗体力')
  expect(html).toContain('159 / 360')
  expect(html).toContain('预计回满时间')
})

it('轨外回执区分计划与实耗，显示零印鉴和出招轴，旧日志不再提示阻塞', async () => {
  const details = {
    season:'节理环线', station:2, record_before:0, record_after:3, ticket_total:[3,30],
    open_lanes:['up','down'], pending_action:true, verified_presets:[2],
    parties:{teams:{up:{preset:2,members:['甲','乙','丙','丁'],rotation:{summary_lines:['先由丁提供增益']}}}},
    supplies:{picks:{up:{selected:'核心锚定',cost:150,reasons:['已为下行预留其他补给']}}},
    feathers_spent:0, claim_submitted:false, record_overwritten:false,
  }
  const step = {step:'trackless_realm', name:'轨外之境', status:'partial', details}
  const html = await renderToString(h(RunReport, {runId:'realm', result:{steps:[step]}}))
  expect(html).not.toContain('上次操作待核对')
  expect(html.replace(/<!--.*?-->/g,'')).toContain('印鉴 0 → 3 / 3')
  expect(html).toContain('实耗 0 幽翎羽')
  expect(html).toContain('预计 150 幽翎羽')
  expect(html).toContain('四槽头像已核对')
  expect(html).toContain('上行 · 甲、乙、丙、丁')
  expect(html).toContain('先由丁提供增益')
  expect(html).toContain('下行 · 未配齐')
  expect(html).not.toContain('中行 ·')
  expect(html).not.toContain('已核实返回大世界')
})


it('轨外跳过保留每次印鉴和落败行，不将未核分结果显示成零星', async () => {
  const details = {
    team_mode:'game', buff_mode:'skip', record_before:1, record_after:2, record_overwritten:true,
    protected_stations:{3:3,4:1}, attempts:[
      {station:1,attempt:1,stars:2,retained:2},
      {station:1,attempt:2,stars:1,retained:2},
      {station:2,attempt:1,defeated_lane:'down'},
      {station:5,attempt:1,stars:null,retained:1},
    ],
  }
  const step = {step:'trackless_realm', name:'轨外之境', status:'skipped', details}
  const html = (await renderToString(h(RunReport, {runId:'realm',result:{steps:[step]}}))).replace(/<!--.*?-->/g,'')
  expect(html).toContain('已保存更高印鉴')
  expect(html).toContain('本次 1/3 · 保留 2/3')
  expect(html).toContain('下行未通关，已跳过')
  expect(html).toContain('已满星，已跳过')
  expect(html).toContain('第 4 站已有 1/3 印鉴，历史回执，已跳过')
  expect(html).not.toContain('未授权覆盖')
  expect(html).toContain('本次印鉴未读清，保留原成绩')
  expect(html).not.toContain('本次 0/3')
  expect(html).not.toContain('undefined/3')
})

const route = '废弃演训场（警车版 v2）'
function patrol(details: Record<string, unknown>, status='failed') {
  const step = { step:'overworld_v2', name:'警车版', status, message:'未确认角色教学的退出弹窗',
    elapsed_seconds:891.5, details:{ route, total_legs:17, ...details } }
  return renderToString(h(RunReport, { runId:'latest', result:{ steps:[step] } }))
}

it('警车失败只显示本次进度，历史、路线、回执和原始数据按需加载', async () => {
  const legs = Array.from({length:17}, (_,i) => '演训场->路点'+i)
  const previous = { visited_legs:legs, finished:'route', unread:Array(28).fill('按下查看通教学'),
    receipts:Array(211).fill({ name:'甲硬币', quantity:48, run_id:'first', evidence:'coin.png' }) }
  const rounds = [previous, ...Array(15).fill({visited_legs:legs, finished:'route'}), {visited_legs:legs, finished:false}]
  const html = await patrol({ rounds, run_visited_legs:legs, stop_reason:'tutorial_exit_missing',
    run_materials:{}, materials:{甲硬币:5616}, screenshot:'error.png' })
  expect(html.match(/未确认角色教学的退出弹窗/g)).toHaveLength(1)
  expect(html.match(/14 分 52 秒/g)).toHaveLength(1)
  expect(html).toContain('/runs/latest/artifact?name=error.png')
  expect(html).toContain('第 17 圈')
  expect(html).toContain('本次已巡 17 / 17 段')
  expect(html).toContain('无新增拾取记录')
  expect(html).toContain('已完成 16 圈')
  expect(html).toContain('完整结果数据')
  expect(html).not.toMatch(/第 1 圈|按下查看|路点|coin.png|甲硬币|<pre/)
  expect(previous.receipts).toHaveLength(211)
})

it('同圈重试以本次通过的路段和实收为准，保留真实待核对项', async () => {
  const rounds = [{ visited_legs:Array(17).fill('旧路段'), receipts:[{ name:'旧材料', run_id:'other' }],
    unread:['通缉状态', '部分行为被限制', '按下查看通缉教学', '查看 通', '按下查看通教学', '星石', '星石'] }]
  const html = await patrol({ rounds, run_visited_legs:['起点->东岸'], run_materials:{甲硬币:48}, materials:{旧材料:7, 甲硬币:96} })
  expect(html).toContain('本次已巡 1 / 17 段')
  expect(html).toContain('甲硬币 × 48')
  expect(html).not.toMatch(/待核对.*按下查看|查看通|通缉状态|部分行为被限制|旧材料|旧路段/)
  expect(html.match(/星石/g)).toHaveLength(1)
  expect(rounds[0]!.unread).toHaveLength(7)
})

it('游戏日已完成时不把上一次的路线当成本次进度', async () => {
  const html = await patrol({ stop_reason:'already_done', run_visited_legs:[], run_materials:{},
    rounds:[{visited_legs:['此前路线'], finished:'route'}] }, 'skipped')
  expect(html).toContain('已完成 1 圈')
  expect(html).not.toMatch(/本次已巡|此前路线|无新增拾取记录|第 1 圈/)
})

it('警车截图只在展开时加载，其他模块仍可直接看图', async () => {
  const result = { evidence:{ mail_reward:'mail.png', police_doorstep_1797688862634694177:'gate.png',
    overworld_v2_failed:'failed.png' } }
  const html = await renderToString(h(RunReport, { runId:'mixed', result }))
  expect(html).toContain('警车现场截图（2 张）')
  expect(html).toContain('/runs/mixed/artifact?name=mail.png')
  expect(html).not.toMatch(/gate.png|failed.png/)
})

it('警车受阻时可直接查看现场和地图，首屏不下载两张图片', async () => {
  const details = { route, total_legs:17, run_visited_legs:Array(13).fill('路段'), evidence:'blocked.png', map_evidence:'map.png' }
  const result = { steps:[{ step:'overworld_v2', status:'partial', message:'已巡 13/17，第 14 段受阻，已消星返回', details }],
    evidence:{ camp_circuit_blocked_1797693044145794168:details.evidence, camp_circuit_blocked_1797693044145794168_map:details.map_evidence } }
  const html = await renderToString(h(RunReport, { runId:'partial', result }))
  expect(html.match(/已巡/g)).toHaveLength(1)
  expect(html).toContain('第 14 段受阻，已消星返回')
  expect(html).toContain('警车现场截图（2 张）')
  expect(html).toContain('/runs/partial/artifact?name=blocked.png')
  expect(html).toContain('/runs/partial/artifact?name=map.png')
  expect(html).not.toMatch(/<img|camp_circuit_blocked/)
})

it('大量实收和待核对材料在首屏只汇总种类数', async () => {
  const items = Array.from({length:20}, (_,i) => '材料'+i)
  const html = await patrol({ rounds:[{unread:items}], run_visited_legs:[],
    run_materials:Object.fromEntries(items.map(name=>[name, 1])) })
  expect(html).toContain('本次实收 20 种材料')
  expect(html).toContain('本圈数量待核对 20 种')
  expect(html).not.toContain('材料19')
})

it('旧版单项回执不虚构本次进度，仍保留圈次和失败原因', async () => {
  const result = { status:'failed', message:'入桥偏航', details:{ route, total_legs:17, rounds:[{visited_legs:['东岸']}] } }
  const html = await renderToString(h(RunReport, { runId:'older', result }))
  expect(html).toContain('第 1 圈')
  expect(html).toContain('已巡 1 / 17 段')
  expect(html).not.toContain('本次已巡')
  expect(html.match(/入桥偏航/g)).toHaveLength(1)
})

it('只有一圈时不显示折叠入口，保留普通巡场的到访和材料目标', async () => {
  const result = { details:{ route:'废弃演训场', total_points:5, material_targets:{星石:8},
    rounds:[{ visited:['山脚'], materials:{星石:3} }] } }
  const html = await renderToString(h(RunReport, { runId:'single', result }))
  expect(html).toContain('第 1 圈 · 已巡 1 / 5 点')
  expect(html).toContain('星石 本轮 3 / 8')
  expect(html).not.toContain('本游戏日此前')
})
