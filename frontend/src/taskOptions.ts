import type { Task } from './api'

export const commonTaskIds = ['daily_routine','stamina_farm','weekly_boss','city_vitality','account_status','cloud_time']
export const scheduledTaskIds = ['daily_routine','cloud_time','stamina_farm','weekly_boss','city_vitality']
export function commonTasks(tasks: Task[], schedulable=false) {
  return (schedulable?scheduledTaskIds:commonTaskIds).flatMap(id=>tasks.filter(t=>t.id===id&&(!schedulable||t.schedulable)))
}
