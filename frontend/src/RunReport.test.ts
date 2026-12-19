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

it('警车巡场只展开最新一圈，历史回执保留原序号并过滤通缉提示', async () => {
  const rounds = [
    { visited_legs:['首圈'], receipts:[{ name:'甲硬币', quantity:48, run_id:'first', evidence:'coin.png' }] },
    { visited_legs:['次圈'], unread:['通缉状态', '部分行为被限制'] },
    { visited_legs:['末圈'], unread:[...Array(211).fill('按下查看通缉教学'), '查看通', '按下查看通教学', '星石', '星石'] },
  ]
  const result = { steps:[{ step:'overworld_v2', details:{ route:'废弃演训场（警车版 v2）', total_legs:17, rounds } }] }
  const html = await renderToString(h(RunReport, { runId:'latest', result }))
  const report = html.split('完整结果数据')[0]!
  const [latest, history] = report.split('<details class="patrol-rounds"')
  expect(latest).toContain('第 3 圈 · 已巡 1 / 17 段')
  expect(latest).not.toContain('首圈')
  expect(history).toContain('本游戏日此前 2 圈')
  expect(history).toContain('第 2 圈')
  expect(history).toContain('第 1 圈')
  expect(history).toContain('/runs/first/artifact?name=coin.png')
  expect(report).not.toMatch(/按下查看|查看通|通缉状态|部分行为被限制/)
  expect(report.match(/星石/g)).toHaveLength(1)
  expect(rounds[2]!.unread).toHaveLength(215)
})

it('只有一圈时不显示折叠入口，保留普通巡场的到访和材料目标', async () => {
  const result = { details:{ route:'废弃演训场', total_points:5, material_targets:{星石:8},
    rounds:[{ visited:['山脚'], materials:{星石:3} }] } }
  const html = await renderToString(h(RunReport, { runId:'single', result }))
  expect(html).toContain('第 1 圈 · 已巡 1 / 5 点')
  expect(html).toContain('星石 本轮 3 / 8')
  expect(html).not.toContain('本游戏日此前')
})
