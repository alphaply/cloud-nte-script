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
