// PC and low-CPU NAS estimates in tenths of a minute. Count entry per
// session, including the separate Monday league, never per module.
type Minutes = [number, number]
const costs: Record<string, Minutes> = {
  entry: [12, 18], cloud_check: [0, 0], redeem: [4, 6], mail: [4, 6],
  stamina: [46, 57], weekly: [30, 30], coffee: [5, 8], furniture: [10, 15],
  courier: [35, 53], pearls: [8, 12], gifts: [25, 38], volleyball: [120, 141],
  // Eight 18-point rounds for Sunday's remaining 140 vitality, after courier.
  city_vitality: [51, 59], overworld_v2: [155, 172], activity_rewards: [10, 14],
}

type Session = { modules: { kind: string; params?: Record<string, unknown> }[] }

export function sessionMinutes(session: Session): Minutes {
  const total = [...costs.entry]
  for (const { kind, params } of session.modules) {
    for (const device of [0, 1]) {
      total[device] += costs[kind][device]
      if (kind === 'stamina' && params?.auto_weekly_first) total[device] += costs.weekly[device]
    }
  }
  return [total[0] / 10, total[1] / 10]
}

export function weeklyEstimate(parts: (Session & { weekdays: number[] })[]) {
  const totals = [0, 0]
  for (const part of parts) {
    const minutes = sessionMinutes(part)
    totals.forEach((_, i) => { totals[i] += minutes[i] * part.weekdays.length })
  }
  return `全周约 PC ${totals[0].toFixed(1)} 分钟\nNAS ${totals[1].toFixed(1)} 分钟`
}
