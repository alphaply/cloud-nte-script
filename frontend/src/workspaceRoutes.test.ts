import { expect, it } from 'vitest'
import { panelFor, paths } from './workspaceRoutes'

it('兼容原工作台、计划与记录页面，并保留二级导航',()=>{
  const cases:Record<string,string>={
    '':'workspace', overview:'workspace',accounts:'workspace',taygedo:'workspace/taygedo',routine:'plans',schedules:'plans/schedules',
    runs:'records',activity:'records/activity',queue:'records/queue',system:'system',
  }
  for(const [old,path] of Object.entries(cases)){
    expect(paths[panelFor(old)!]).toBe(path)
    expect(panelFor(path)).toBe(panelFor(old))
  }
  expect(panelFor('system',true)).toBe('accounts')
  expect(panelFor('workspace/taygedo',true)).toBe('accounts')
  expect(panelFor('taygedo',true)).toBe('accounts')
  expect(panelFor('constructor')).toBeUndefined()
})
