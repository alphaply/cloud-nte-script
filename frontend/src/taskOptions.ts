import type { Task } from './api'

export const commonTaskIds = ['daily_routine','stamina_farm','city_vitality','cloud_management']
export const scheduledTaskIds = ['daily_routine','city_vitality']
export function commonTasks(tasks: Task[], schedulable=false) {
  return (schedulable?scheduledTaskIds:commonTaskIds).flatMap(id=>tasks.filter(t=>t.id===id&&(!schedulable||t.schedulable)))
}
