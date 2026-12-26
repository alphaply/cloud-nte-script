// Keep panel names local to dashboard polling while exposing stable public URLs.
export const paths:Record<string,string>={
  accounts:'workspace', taygedo:'workspace/taygedo', routine:'plans', schedules:'plans/schedules',
  runs:'records', activity:'records/activity', queue:'records/queue', system:'system',
}
const aliases = new Map<string,string>([['overview','accounts']])
for(const [panel,path] of Object.entries(paths)){
  aliases.set(panel,panel)
  aliases.set(path,panel)
}
export function panelFor(page:string, shared=false){
  const panel=aliases.get(page||'workspace')
  return shared && (panel==='system' || panel==='taygedo') ? 'accounts' : panel
}
