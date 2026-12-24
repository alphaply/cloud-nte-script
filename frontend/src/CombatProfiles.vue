<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import CombatCatalogStatus from './CombatCatalogStatus.vue'
import { NButton, NInput, NInputNumber, NSelect, NSwitch, useMessage } from 'naive-ui'
import { api, shareId } from './api'
import { editablePack, fetchCatalog, profileLimit, roleNames, type Catalog, type Pack, type Profile, type TeamPlan } from './profileStrategies'
import { characterGuide, guides } from './guides'
import GuideLink from './GuideLink.vue'
import ProfileImport from './ProfileImport.vue'
const props = withDefaults(defineProps<{
  modelValue: Pack
  builtin: Pack
  defaults: Omit<Profile, 'character'>
  scope?: string
  accountId?: string
  preferredMainDps?: string | null
  inherited?: boolean
  sequence?: boolean
}>(), { scope: '当前表单' })
const emit=defineEmits<{
  'update:modelValue': [value: Pack]
  'update:preferredMainDps': [value: string | null]
  catalogLoaded: [value: Catalog]
}>()
const catalog = ref<Catalog>(), catalogError = ref(''), previewError = ref('')
const roster = computed(() => catalog.value ? editablePack(catalog.value) : props.builtin)
const paths = computed(() => new Map((catalog.value?.profiles || []).map(p => [p.character, p.guide_path || ''])))
const choices = computed(() => Array.from(new Set([...roster.value.profiles, ...props.modelValue.profiles].map(p => p.character)))
  .map(value => ({label: value, value})))
const team = ref<string[]>([]), plan = ref<TeamPlan>()
onMounted(async () => {
  if (shareId) return
  try {
    catalog.value = await fetchCatalog()
    emit('catalogLoaded', catalog.value)
  } catch (e) { catalogError.value = (e as Error).message + '，仍可使用已有方案。' }
})
watch([team, catalog, () => props.modelValue, () => props.preferredMainDps, () => props.accountId], (_, __, invalidate) => {
  plan.value = undefined
  previewError.value = ''
  if (!team.value.length || shareId) return
  let stale = false
  const timer = setTimeout(async () => {
    try {
      const result = await api<TeamPlan>('/catalog/plan-preview', 'POST', {
        names: team.value, preferred_main_dps: props.preferredMainDps || null,
        account_id: props.accountId, custom_overrides: props.modelValue,
      })
      if (!stale) plan.value = result
    } catch (e) { if (!stale) previewError.value = (e as Error).message }
  }, 180)
  invalidate(() => { stale = true; clearTimeout(timer) })
}, { deep: true })
const name=ref<string|null>(null), file=ref<HTMLInputElement|null>(null), importing=ref(false), message=useMessage()
const roles=Object.entries(roleNames).map(([value,label])=>({value,label}))
const review=ref<{pack?:Pack; filename?:string}>()
const selectedGuide=computed(()=>characterGuide(name.value || '', paths.value))
const lastApply=ref<{previous:Pack; fingerprint:string}>()
const canUndo=computed(()=>lastApply.value && JSON.stringify(props.modelValue)===lastApply.value.fingerprint)
function applyPack(next:Pack){
  lastApply.value={previous:props.modelValue,fingerprint:JSON.stringify(next)}
  emit('update:modelValue',next)
  review.value=undefined
  message.success(props.scope==='时段'?'已更新时段草稿，请应用时段并保存周计划':'已更新当前草稿，请核对后保存')
}
function undo(){
  if(canUndo.value && lastApply.value) emit('update:modelValue',lastApply.value.previous)
  lastApply.value=undefined
}
const orders=[{value:'e,q',label:'E → Q'},{value:'q,e',label:'Q → E'},{value:'e',label:'仅 E'},{value:'q',label:'仅 Q'}]
function setOrder(profile:Profile,value:string){profile.skill_order=value.split(',') as ('e'|'q')[]}
function add(){
  const input=name.value?.trim() || ''
  const key=input.normalize('NFKC').replace(/\s/g,'').toLowerCase()
  const aliases=catalog.value?.aliases
  const character=aliases && Object.hasOwn(aliases,key) ? aliases[key] : input
  if(!character){message.error('请输入游戏内完整角色名');return}
  if(props.modelValue.profiles.some(p=>p.character===character)){message.error('此角色已有账号策略');return}
  const preset=roster.value.profiles.find(p=>p.character===character)
  emit('update:modelValue',{...props.modelValue,profiles:[...props.modelValue.profiles,JSON.parse(JSON.stringify(preset||{...props.defaults,character}))]})
  name.value=null
}
async function importPack(event:Event){
  const input=event.target as HTMLInputElement, selected=input.files?.[0];input.value=''
  if(!selected)return
  if(selected.size>profileLimit){message.error('策略文件最大 128 KiB');return}
  importing.value=true
  try{
    const checked=await api<Pack>('/routine/combat-profiles/validate','POST',JSON.parse(await selected.text()))
    review.value={pack:checked, filename:selected.name}
  }catch(error){
    const reason=(error as Error).message
    message.error(error instanceof SyntaxError ? '无法解析文件，请选择助手导出的 JSON'
      : reason==='请求失败，请检查输入' ? '档案校验失败，请检查角色重名、字段和参数范围。原档案已保留。' : reason)
  }finally{importing.value=false}
}
function exportPack(){
  const blob=new Blob([JSON.stringify(props.modelValue,null,2)],{type:'application/json'}), url=URL.createObjectURL(blob)
  const link=document.createElement('a');link.href=url;link.download='cloud-nte-combat-profiles.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>
<template>
  <CombatCatalogStatus v-if="!shareId" :catalog="catalog" :overrides="modelValue" :inherited="inherited" :sequence="sequence" :error="catalogError"/>
  <p v-else-if="inherited" class="helper">继承全局角色档案</p>
  <details v-if="!inherited" class="profiles"><summary>队伍适配与角色档案 · 自定义覆盖 {{ modelValue.profiles.length }} 位</summary>
    <p class="helper">优先用当前自定义参数，再匹配已同步档案、内置档案。未识别的槽位继续使用通用策略。</p>
    <section v-if="!shareId && !review" class="team-preview">
      <b>自动配队排轴预览</b>
      <span class="helper">按槽位顺序选择 1–4 人，可输入未收录的名字。预览队伍不会改变游戏编队。</span>
      <NSelect v-model:value="team" multiple filterable tag clearable :max="4" :options="choices" placeholder="依次选择队员"/>
      <NSelect :value="preferredMainDps || null" clearable filterable :options="choices" placeholder="优先主输出（可选，随草稿保存）" @update:value="value => emit('update:preferredMainDps',value)"/>
      <div v-if="plan" aria-live="polite">
        <strong>可触发环合：{{ plan.active_reactions.join('、') || (catalog?.source==='remote' ? '未匹配' : '请先同步在线资源') }}</strong>
        <p v-for="(line,index) in plan.summary_lines" :key="index">{{ line }}</p>
      </div>
      <span v-if="previewError" role="alert">{{ previewError }}</span>
    </section>
    <div v-if="!review" class="profile-toolbar strategy-links">
      <NButton type="primary" secondary :disabled="importing" @click="review={}">获取角色策略</NButton>
      <GuideLink :href="guides.team">配队教程</GuideLink>
      <GuideLink :href="guides.profiles">档案说明</GuideLink>
    </div>
    <ProfileImport v-if="review" :current="modelValue" :builtin="roster" :teaching="builtin" :paths="paths" :scope="scope"
      :imported="review.pack" :filename="review.filename" @close="review=undefined" @backup="exportPack" @apply="applyPack"/>
    <div v-show="!review" class="profile-toolbar">
      <NSelect v-model:value="name" filterable tag :options="choices" placeholder="选择或输入角色名"/>
      <GuideLink v-if="selectedGuide" :href="selectedGuide">{{name}}出招说明</GuideLink>
      <NButton :disabled="modelValue.profiles.length>=100" @click="add">添加账号策略</NButton>
      <NButton :loading="importing" @click="file?.click()">导入 JSON</NButton><NButton @click="exportPack">导出 JSON</NButton>
      <input ref="file" type="file" accept="application/json,.json" hidden @change="importPack"/>
    </div>
    <p class="helper">{{scope}}自定义覆盖 {{modelValue.profiles.length}} 位角色。保存后下次任务生效。</p>
    <template v-if="!review">
      <NButton v-if="canUndo" size="small" @click="undo">撤销本次导入</NButton>
      <label class="version">档案版本<NInput v-model:value="modelValue.version" :maxlength="80"/></label>
      <div v-for="(profile,index) in modelValue.profiles" :key="profile.character" class="profile-card">
        <div class="profile-title">
          <b>{{profile.character}}</b>
          <GuideLink v-if="characterGuide(profile.character, paths)" :href="characterGuide(profile.character, paths)!">出招说明</GuideLink>
          <NButton size="small" quaternary type="error" @click="emit('update:modelValue',{...modelValue,profiles:modelValue.profiles.filter((_,i)=>i!==index)})">移除覆盖</NButton>
        </div>
        <div class="profile-grid">
          <label>角色定位<NSelect v-model:value="profile.role" :options="roles"/></label>
          <label>开场优先级<NInputNumber v-model:value="profile.priority" :min="0" :max="100"/></label>
          <label>技能顺序<NSelect :value="profile.skill_order.join(',')" :options="orders" @update:value="(value:string)=>setOrder(profile,value)"/></label>
          <label>普通驻场（秒）<NInputNumber v-model:value="profile.field_seconds" :min="0.5" :max="30" :step="0.1"/></label>
          <label>Q 后保留驻场（秒）<NInputNumber v-model:value="profile.burst_seconds" :min="0" :max="30" :step="0.5"/></label>
          <label>Q 最短重按间隔（秒）<NInputNumber v-model:value="profile.ultimate_lock_seconds" :min="0.5" :max="60" :step="0.5"/></label>
          <label>冷却状态回场复查（秒）<NInputNumber v-model:value="profile.cooldown_recheck_seconds" :min="1" :max="30" :step="1"/></label>
          <label>Q 后允许一次强化 E<NSwitch v-model:value="profile.enhanced_e_after_q"/></label>
          <label>爆发期间可重复亮起的 E<NSwitch v-model:value="profile.repeat_e_during_burst"/></label>
        </div>
        <details class="timings"><summary>按键与动作等待</summary><div class="profile-grid">
          <label>E 按住（秒）<NInputNumber v-model:value="profile.e_hold_seconds" :min="0.01" :max="2" :step="0.01"/></label>
          <label>Q 按住（秒）<NInputNumber v-model:value="profile.q_hold_seconds" :min="0.01" :max="2" :step="0.01"/></label>
          <label>E 动作等待（秒）<NInputNumber v-model:value="profile.e_settle_seconds" :min="0.1" :max="5" :step="0.1"/></label>
          <label>Q 动作等待（秒）<NInputNumber v-model:value="profile.q_settle_seconds" :min="0.1" :max="8" :step="0.1"/></label>
        </div></details>
      </div>
    </template>
  </details>
</template>
<style scoped>
.profiles { margin-top:20px; border-top:1px solid var(--border); padding-top:16px; }
.team-preview { display:grid; gap:10px; padding:14px; border-radius:10px; background:var(--surface-muted); font-size:13px; overflow-wrap:anywhere; }
.team-preview p { margin:6px 0; }
.profiles summary { cursor:pointer; font-weight:600; color:var(--text-secondary); }
.profile-toolbar { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
.profile-toolbar>.n-select { flex:1; min-width:180px; }
.version { display:grid; gap:7px; max-width:300px; font-size:13px; }
.profile-card { border:1px solid var(--border); border-radius:10px; padding:16px; margin-top:14px; background:var(--surface-muted); }
.profile-title { display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; gap:6px; flex-wrap:wrap; overflow-wrap:anywhere; }
.profile-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr)); gap:14px; }
.profile-grid label { display:grid; gap:7px; font-size:12px; color:var(--muted); min-width:0; }
.timings,.timings .profile-grid { margin-top:14px; }
.strategy-links { margin:8px 0 12px; }
.profiles .helper { font-size:13px; line-height:1.7; }
@media(max-width:600px){.profile-toolbar>.n-select{flex-basis:100%}}
</style>
