export function fixedRuns(settings: Record<string, unknown>) {
  return settings.run_mode === 'fixed_runs' || settings.claim_rewards === false
}

export function describeChess(settings: Record<string, unknown>) {
  const mode = settings.mode === 'challenge' ? '挑战赛' : settings.mode === 'auto' ? '自动模式' : '常规赛'
  const build = settings.archetype === 'cotton_fluff' ? '棉绒绒 · 最强之矛' : '分解者 · 最强之盾'
  const target = fixedRuns(settings) ? `固定 ${settings.max_matches ?? 1} 局，不兑换` : '拿满奖励并清空商店'
  return [target, mode, build].join(' · ')
}
