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
