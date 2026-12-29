<script setup lang="ts">
import { defaultTimeoutMinutes, protectionHint, setProtectionMinutes } from './protection'
import ModuleExpiry from './ModuleExpiry.vue'
import { watchModuleExpiry, expiryLabel } from './moduleExpiry'
import { computed,ref,watch } from 'vue'
import { NButton,NCheckbox,NCheckboxGroup,NEmpty,NInput,NInputNumber,NSelect,NSwitch,NTag,useDialog,useMessage } from 'naive-ui'
import { api,type Account,type Run } from './api'
import { cloneData,clonePlan,hydratePlan,instanceId,newModuleParams,planBody,type Plan,type ModuleCatalog } from './plans'
import { moduleSummary, weekdayIn } from './weekPlan'
import ModuleParameters from './ModuleParameters.vue'
import PlanTimingEditor from './PlanTimingEditor.vue'
import CombatProfiles from './CombatProfiles.vue'
import StaminaBalance from './StaminaBalance.vue'
const props=defineProps<{accounts:Account[];target?:{accountId:string;planId:string}|null;allowedIds?:string[];inheritedMinutes?:number;moduleDefaults?:Record<string,Record<string,any>>}>()
const emit=defineEmits<{open:[run:Run];saved:[]}>()
const dialog=useDialog(), message=useMessage(), account=ref<string|null>(null), plans=ref<Plan[]>([]), draft=ref<Plan|null>(null), catalog=ref<ModuleCatalog|null>(null), targets=ref<any>(null), saved=ref(''), busy=ref(false), addKind=ref<string|null>(null), preview=ref<any>(null)
watchModuleExpiry(catalog)
const protection = computed(() => {
  if (!draft.value) return ''
  const { defaults, modules, timeout_seconds } = draft.value
  const day = weekdayIn(defaults.timezone, new Date(Date.now() - defaults.refresh_hour * 3600000))
  return protectionHint(modules.filter(m => !m.weekdays || m.weekdays.includes(day)), timeout_seconds)
})
const dirty=computed(()=>!!draft.value&&JSON.stringify(draft.value)!==saved.value)
const available=(kind:string)=>catalog.value?.modules.find(m=>m.kind===kind)?.available!==false
const names=computed(()=>Object.fromEntries((catalog.value?.modules||[]).map(m=>[m.kind,m.name])))
const options=computed(()=>props.accounts.map(a=>({label:a.name,value:a.id})))
const visiblePlans=(items:Plan[])=>props.allowedIds?items.filter(p=>props.allowedIds!.includes(p.id!)):items
let version=0
watch(()=>props.accounts,accounts=>{if(!account.value&&accounts.length)account.value=props.target?.accountId||accounts[0]!.id},{immediate:true})
watch(account,()=>void load(),{immediate:true})
async function load(){if(!account.value)return;const request=++version;busy.value=true;try{const [p,c,t]=await Promise.all([api<Plan[]>(`/accounts/${account.value}/plans`),api<ModuleCatalog>('/modules'),api<any>('/routine/catalog')]);if(request!==version)return;plans.value=visiblePlans(p);catalog.value=c;targets.value={...t,accountId:account.value};select(plans.value.find(x=>x.id===(props.target?.planId||draft.value?.id))||plans.value[0]||null)}catch(e){message.error((e as Error).message)}finally{if(request===version)busy.value=false}}
function select(plan:Plan|null){draft.value=plan&&catalog.value?hydratePlan(plan,catalog.value):null;saved.value=JSON.stringify(draft.value);preview.value=null}
async function create(preset='daily'){if(!account.value||!catalog.value)return;try{const p=await api<Plan>(`/accounts/${account.value}/plans/presets/${preset}`);draft.value=hydratePlan(p,catalog.value);saved.value='';preview.value=null}catch(e){message.error((e as Error).message)}}
function confirmAdd(){if(draft.value?.modules.some(m=>m.kind===addKind.value)){dialog.warning({title:"确认添加",content:"已添加「"+names.value[addKind.value!]+"」，确认再添加吗？",positiveText:"确认添加",negativeText:"取消",onPositiveClick:addModule})}else addModule()}
function addModule(){
  if(!draft.value||!catalog.value||!addKind.value||!available(addKind.value))return
  const def=catalog.value.modules.find(m=>m.kind===addKind.value)!
  const params=props.moduleDefaults?.[def.kind] ?? Object.fromEntries(def.fields.map(key=>[key,(draft.value!.defaults as any)[key]??(catalog.value!.defaults as any)[key]]))
  const row={id:instanceId(),kind:def.kind,enabled:def.available!==false,params:newModuleParams(def.kind,params)}
  if(def.kind==='cloud_check')draft.value.modules.unshift(row)
  else draft.value.modules.push(row)
  addKind.value=null
}
function move(i:number,offset:number){if(!draft.value)return;const rows=draft.value.modules;[rows[i],rows[i+offset]]=[rows[i+offset]!,rows[i]!]}
function duplicate(i:number){if(!draft.value)return;const row=cloneData(draft.value.modules[i]!);row.id=instanceId();draft.value.modules.splice(i+1,0,row)}
async function save(){if(!draft.value||!account.value)return false;busy.value=true;try{const path=`/accounts/${account.value}/plans${draft.value.id?'/'+draft.value.id:''}`;const next=await api<Plan>(path,draft.value.id?'PUT':'POST',planBody(draft.value));select(next);plans.value=visiblePlans(await api<Plan[]>(`/accounts/${account.value}/plans`));emit('saved');message.success('清单已保存');return true}catch(e){message.error((e as Error).message);return false}finally{busy.value=false}}
function confirmRun(){if(!draft.value)return;dialog.info({title:"确认执行",content:draft.value.name+" · "+draft.value.modules.filter(m=>m.enabled).map(m=>names.value[m.kind]).join("、")+(protection.value?"。"+protection.value:""),positiveText:dirty.value?"保存并执行":"确认执行",negativeText:"取消",onPositiveClick:run})}
async function run(){if(!draft.value||!account.value)return;if((dirty.value||!draft.value.id)&&!await save())return;busy.value=true;try{emit('open',await api<Run>('/runs','POST',{account_id:account.value,task_id:'routine_plan',params:{plan_id:draft.value.id}}))}catch(e){message.error((e as Error).message)}finally{busy.value=false}}
async function estimate(){if(!draft.value||!account.value)return;try{preview.value=await api(`/accounts/${account.value}/plans/preview`,'POST',planBody(draft.value))}catch(e){message.error((e as Error).message)}}
function discard(){if(!saved.value){select(plans.value[0]||null);return}draft.value=JSON.parse(saved.value)}
async function remove(){if(!draft.value?.id||draft.value.is_default||!account.value)return;busy.value=true;try{await api(`/accounts/${account.value}/plans/${draft.value.id}`,'DELETE');draft.value=null;await load();emit('saved')}catch(e){message.error((e as Error).message)}finally{busy.value=false}}
</script>
<template>
  <NEmpty v-if="!accounts.length" description="添加账号后，即可编排任务清单"/>
  <div v-else class="plan-workspace">
    <div v-if="!allowedIds" class="plan-toolbar panel"><NSelect v-model:value="account" :options="options" :disabled="dirty||busy" aria-label="配置账号"/><NButton :disabled="dirty||busy" @click="create()">＋ 新建清单</NButton></div>
    <div class="plan-layout">
      <aside class="plan-library"><button v-for="p in plans" :key="p.id" :class="{selected:p.id===draft?.id}" :disabled="dirty||busy" @click="select(p)"><strong>{{p.name}}</strong><small>{{p.modules.filter(m=>m.enabled).length}} 个模块 · {{p.enabled?'已启用':'已停用'}}</small></button><p>每套清单独立保存参数。早间、晚间和周末可以安排不同内容。</p></aside>
      <div v-if="draft&&catalog&&targets" class="plan-document">
        <section class="panel"><div class="editor-title"><NInput v-model:value="draft.name" placeholder="清单名称" size="large"/><NSwitch v-model:value="draft.enabled" aria-label="启用清单"/></div>
          <div v-if="!allowedIds" class="preset-actions"><span>快速配置</span><NButton size="small" :disabled="dirty" @click="create('daily')">基础日常</NButton><NButton size="small" :disabled="dirty" @click="create('evening')">晚间清体力</NButton><NButton size="small" :disabled="dirty" @click="create('saturday')">周六收菜</NButton><NButton size="small" :disabled="dirty" @click="draft=clonePlan(draft);saved=''">复制清单</NButton></div>
          <details class="timing-section" :open="!draft.id"><summary>运行时间 <span>{{draft.timings.filter(t=>t.enabled).length}} 个已启用</span></summary><div v-for="(timing,i) in draft.timings" :key="timing.id" class="timing-item"><PlanTimingEditor v-model="draft.timings[i]!"/><NButton text type="error" size="small" @click="draft.timings.splice(i,1)">移除此时间</NButton></div><NButton size="small" @click="draft.timings.push({id:instanceId(),cron:'0 20 * * *',timezone:draft.defaults.timezone,enabled:false})">＋ 添加运行时间</NButton><p class="helper">新时间默认停用；同一账号的多套清单按到期顺序执行。</p></details>
          <div class="field-grid"><label>任务保护上限（分钟）
            <NInputNumber :value="draft.inherit_timeout ? null : Math.ceil((draft.timeout_seconds ?? defaultTimeoutMinutes * 60) / 60)"
              :placeholder="'继承默认 · '+(inheritedMinutes ?? defaultTimeoutMinutes)+' 分钟'" clearable :min="1" :max="420" :precision="0"
              @update:value="v => setProtectionMinutes(draft!, v, inheritedMinutes)"/>
          </label></div>
          <p class="helper">{{protection || '各模块的轮数与时限同时生效。'}}</p>
        </section>
        <section class="panel checklist-panel"><div class="section-title"><h2>任务清单</h2><span class="subtle">按顺序执行 · 每项独立参数</span></div>
          <NEmpty v-if="!draft.modules.length" description="从下方选择需要的模块"/>
          <article v-for="(module,i) in draft.modules" :key="module.id" class="module-card" :class="{disabled:!module.enabled||!available(module.kind)}"><details><summary><NCheckbox v-model:checked="module.enabled" :disabled="catalog.modules.find(m=>m.kind===module.kind)?.available===false" @click.stop/><span class="module-index">{{i+1}}</span><b>{{names[module.kind]}}<ModuleExpiry :module="catalog.modules.find(m=>m.kind===module.kind)"/></b><span class="module-summary">{{module.enabled?(moduleSummary(module,catalog.modules.find(m=>m.kind===module.kind))||'展开设置'):'已停用'}}</span></summary><div v-if="available(module.kind)" class="module-weekdays"><span>执行星期</span><NCheckboxGroup :value="module.weekdays||[1,2,3,4,5,6,7]" @update:value="value=>module.weekdays=value.map(Number)"><NCheckbox v-for="(day,di) in ['一','二','三','四','五','六','日']" :key="day" :value="di+1">周{{day}}</NCheckbox></NCheckboxGroup></div><ModuleParameters v-if="available(module.kind)" v-model="module.params" :kind="module.kind" :protection="protection" :catalog="targets" :help="catalog.modules.find(m=>m.kind===module.kind)?.help"/></details><div class="module-actions"><NButton size="tiny" quaternary :disabled="i===0" :aria-label="`上移${names[module.kind]}`" @click="move(i,-1)">↑</NButton><NButton size="tiny" quaternary :disabled="i===draft.modules.length-1" :aria-label="`下移${names[module.kind]}`" @click="move(i,1)">↓</NButton><NButton size="tiny" quaternary :disabled="!available(module.kind)" @click="duplicate(i)">复制</NButton><NButton size="tiny" quaternary type="error" @click="draft.modules.splice(i,1)">移除</NButton></div></article>
          <div class="add-module"><NSelect v-model:value="addKind" filterable placeholder="添加一个模块…" :options="catalog.modules.map(m=>({label:[m.name,expiryLabel(m.expires_at,m.available===false)].filter(Boolean).join(' · '),value:m.kind,disabled:m.available===false}))"/><NButton :disabled="!addKind||!available(addKind)||draft.modules.length>=50" @click="confirmAdd">添加</NButton></div>
          <p class="helper">适配中的模块可以先查看要求并保存参数，验证完成前保持停用。</p>
        </section>
        <section class="panel">
          <NCheckbox v-model:checked="draft.inherit_advanced">沿用系统或账号高级参数</NCheckbox>
          <details v-if="!draft.inherit_advanced"><summary>战斗与异常处理</summary><div class="shared-options"><NCheckbox v-model:checked="draft.defaults.continue_on_step_failure">单个模块失败后继续其他模块</NCheckbox><div class="field-grid"><label>单场战斗上限（秒）<NInputNumber v-model:value="draft.defaults.combat.timeout_seconds" :min="30" :max="1800"/></label><label>游戏日刷新小时<NInputNumber v-model:value="draft.defaults.refresh_hour" :min="0" :max="23"/></label></div><NCheckbox v-model:checked="draft.defaults.combat.auto_dodge">声音闪避与反击</NCheckbox><details><summary>角色战斗档案</summary><CombatProfiles :account-id="account || undefined" :sequence="draft.defaults.combat.mode === 'sequence'" v-model:preferred-main-dps="draft.defaults.combat.preferred_main_dps" v-model="draft.defaults.combat.character_profiles" :builtin="targets.combat_profiles" :defaults="targets.default_combat_profile"/></details></div></details></section>
        <section v-if="preview" class="panel forecast">
          <StaminaBalance v-if="preview.modules.length" :reading="accounts.find(a=>a.id===account)?.stamina"/>
          <h3>下次执行预估</h3><p v-for="item in preview.modules" :key="item.module_id">{{item.estimated_count!=null?`预计完成 ${item.estimated_count}/${item.planned_count} 次，消耗 ${item.estimated_cost} 体力`:'需要执行时采样'}} · {{item.message}}</p><small>{{preview.notice}}</small>
        </section>
        <div class="editor-save"><NTag v-if="dirty" type="warning">未保存</NTag><NButton v-if="dirty" :disabled="busy" @click="discard">放弃修改</NButton><NButton :disabled="busy" @click="estimate">预估下次执行</NButton><NButton v-if="draft.id&&!draft.is_default" text type="error" :disabled="busy" @click="remove">删除清单</NButton><NButton type="primary" :loading="busy" :disabled="!dirty" @click="save">保存清单</NButton><NButton secondary type="primary" :disabled="busy||!draft.enabled||!draft.modules.some(m=>m.enabled&&available(m.kind))" @click="confirmRun">{{dirty?'保存并运行':'运行清单'}}</NButton></div>
      </div>
    </div>
  </div>
</template>
<style scoped>.module-weekdays{display:grid;gap:10px;margin-top:18px;font-size:12px;color:var(--muted)}.module-weekdays .n-checkbox-group{display:flex;flex-wrap:wrap;gap:8px}.plan-toolbar{display:flex;gap:14px;align-items:center;margin-bottom:22px}.plan-toolbar>.n-select{max-width:300px}.plan-layout{display:grid;grid-template-columns:200px minmax(0,1fr);gap:22px}.plan-library{align-self:start;position:sticky;top:20px}.plan-library button{display:block;text-align:left;width:100%;padding:16px;border:1px solid transparent;background:transparent;border-radius:10px;color:var(--text-secondary);margin-bottom:8px}.plan-library button.selected{border-color:var(--accent-border);background:var(--accent-soft);color:var(--accent)}.plan-library strong,.plan-library small{display:block}.plan-library small{font-size:11px;margin-top:7px;color:var(--muted)}.plan-library>p{font-size:12px;color:var(--muted);line-height:1.8;padding:16px}.plan-document{display:grid;gap:18px}.editor-title{display:flex;gap:18px;align-items:center}.editor-title>.n-input{flex:1}.preset-actions{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin-top:18px}.preset-actions>span{font-size:12px;color:var(--muted)}.timing-section{margin-top:24px;border-top:1px solid var(--border);padding-top:18px}.timing-section summary,.shared-options summary{font-size:13px;cursor:pointer;color:var(--text-secondary)}.timing-section summary span{color:var(--muted);margin-left:12px;font-size:11px}.timing-item{display:grid;gap:10px;padding:16px 0;border-bottom:1px solid var(--border);margin-bottom:14px}.timing-item>.n-button{justify-self:end}.module-card{border:1px solid var(--border);border-radius:10px;padding:16px 18px;margin-bottom:12px;background:var(--surface)}.module-card.disabled{background:var(--surface-muted);opacity:.72}.module-card summary{display:flex;align-items:center;gap:12px;cursor:pointer;list-style:none;min-height:28px}.module-card summary b{font-size:14px}.module-index{font-size:11px;color:var(--muted)}.module-summary{margin-left:auto;font-size:11px;color:var(--muted)}.module-actions{display:flex;justify-content:flex-end;gap:4px;margin-top:10px}.add-module{display:flex;gap:12px;margin-top:20px}.add-module>.n-select{flex:1}.editor-save{position:sticky;bottom:12px;padding:16px;background:var(--savebar-bg);backdrop-filter:blur(10px);box-shadow:var(--shadow-soft);border:1px solid var(--accent-border);border-radius:12px;display:flex;justify-content:flex-end;align-items:center;gap:10px;flex-wrap:wrap;z-index:3}.shared-options{display:grid;gap:18px;margin-top:20px}.field-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.field-grid label{font-size:12px;color:var(--text-secondary)}.forecast h3{font-size:14px;margin-bottom:12px}.forecast p,.forecast small{font-size:12px;color:var(--muted);line-height:1.9}@media(max-width:950px){.plan-layout{grid-template-columns:1fr}.plan-library{position:static;display:flex;overflow:auto;gap:8px}.plan-library button{min-width:160px;width:auto}.plan-library>p{display:none}}@media(max-width:600px){.plan-toolbar{padding:16px}.module-card{padding:12px}.module-card summary{gap:8px;flex-wrap:wrap}.module-summary{width:100%;margin-left:48px}.editor-save{bottom:0;padding:12px;gap:8px}.field-grid{grid-template-columns:1fr}}</style>
