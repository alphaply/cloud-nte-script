// APScheduler uses Monday=0, unlike several Unix cron implementations.
export const days = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const
export const dayLabels = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
export type Frequency = 'daily' | 'workdays' | 'weekly' | 'custom'
export type Timing = { frequency: Frequency; time: string; weekdays: string[]; custom: string }

export function parseTiming(cron: string): Timing {
  const fallback: Timing = {frequency:'custom',time:'09:00',weekdays:['mon'],custom:cron}
  const fields = cron.trim().split(/\s+/)
  if(fields.length!==5) return fallback
  const [minute,hour,date,month,week] = fields as [string,string,string,string,string]
  if(!/^\d+$/.test(minute)||!/^\d+$/.test(hour)||+minute>59||+hour>23||date!=='*'||month!=='*') return fallback
  const time = `${hour.padStart(2,'0')}:${minute.padStart(2,'0')}`
  if(week==='*') return {...fallback,time,frequency:'daily'}
  if(['mon-fri','0-4'].includes(week.toLowerCase())) return {...fallback,time,frequency:'workdays',weekdays:days.slice(0,5)}
  const weekdays = week.toLowerCase().split(',').map(v=>/^\d$/.test(v)?days[Number(v)]!:v)
  if(!weekdays.length||weekdays.some(v=>!days.includes(v as typeof days[number]))) return fallback
  return {...fallback,time,frequency:'weekly',weekdays:[...new Set(weekdays)]}
}

export function timingCron(value: Timing): string {
  if(value.frequency==='custom') {
    if(!value.custom.trim()) throw new Error('请填写时间规则')
    return value.custom
  }
  if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(value.time)) throw new Error('请选择有效的运行时间')
  const [hour,minute] = value.time.split(':').map(Number)
  const selected = days.filter(d=>value.weekdays.includes(d))
  if(value.frequency==='weekly'&&!selected.length) throw new Error('请至少选择一天')
  const week = value.frequency==='daily'?'*':value.frequency==='workdays'?'mon-fri':selected.join(',')
  return `${minute} ${hour} * * ${week}`
}

export function scheduleLabel(cron: string): string {
  const value = parseTiming(cron)
  if(value.frequency==='custom') return `自定义 · ${cron}`
  const frequency = value.frequency==='daily'?'每天':value.frequency==='workdays'?'周一至周五':days.filter(d=>value.weekdays.includes(d)).map(d=>dayLabels[days.indexOf(d)]).join('、')
  return `${frequency} ${value.time}`
}
