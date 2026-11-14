import { describe, expect, it } from 'vitest'
import { defaults, normalizedPoint, type Task } from './api'

describe('remote viewport coordinate mapping',()=>{
  it('maps scaled images to the original normalized browser viewport',()=>{
    expect(normalizedPoint({left:100,top:50,width:960,height:540},580,320)).toEqual({x:.5,y:.5})
  })
  it('clamps out-of-bounds pointer positions',()=>{
    expect(normalizedPoint({left:100,top:50,width:960,height:540},-1,2000)).toEqual({x:0,y:1})
  })
})
it('keeps schema safety defaults for paid time and input disabled',()=>{
  const task:Task={id:'probe',name:'Probe',description:'',schedulable:true,params_schema:{properties:{allow_paid_time:{type:'boolean',default:false},exercise_input:{type:'boolean',default:false},timeout_seconds:{type:'integer',default:600}}}}
  expect(defaults(task)).toEqual({allow_paid_time:false,exercise_input:false,timeout_seconds:600})
})
