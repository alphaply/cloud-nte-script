export const handbook = 'https://alphaply.github.io/cloud-nte-docs/'
export const guides = {
  home: handbook,
  week: handbook + 'guide/week.html',
  stamina: handbook + 'guide/stamina.html',
  team: handbook + 'strategies/',
  builder: handbook + 'strategies/builder.html',
  profiles: handbook + 'strategies/settings.html',
}

export function characterGuide(name: string, paths?: Map<string, string>) {
  const path = paths?.get(name.trim())
  if (path && /^[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*(?:\.html|\/)?$/.test(path)) return handbook + path
  const slug = new Map([
    ['伊洛伊', 'yiluoyi'], ['安魂曲', 'anhunqu'], ['明音凛', 'mingyinlin'],
    ['明音', 'mingyinlin'], ['黑羽', 'heiyu'],
  ]).get(name.trim())
  return slug ? guides.team + slug + '.html' : undefined
}
