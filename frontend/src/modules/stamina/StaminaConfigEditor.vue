<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NCheckbox, NInput, NInputNumber, NSelect } from 'naive-ui'
import CombatTeamSelect from '../../CombatTeamSelect.vue'
import { api, type FarmTarget } from '../../api'

type Material = {id:string; name:string; icon:string}
type Entry = {id:string; category:FarmTarget['category']; name:string; aliases:string[]; materials:Material[]; icon:string; entrance:string; stamina_cost:number; supports_double:boolean; runnable:boolean; status_note:string}
type Gap = {name:string; owned:number; needed:number; source?:FarmTarget; acquisition_text?:string[]; source_reason?:string}
type Reading = {value:number|null; observed_at:number|null}
type Preview = {
  current:string; next:string; stop:string
  items:{name:string; icon:string; cost:number|null; portions:number; planned_portions:number; status:string|null; materials:Material[]}[]
  snapshot?:{character?:string; observed_at:number; state:string; materials:Gap[]}
  resources?:Record<string,Reading>
}
const props = defineProps<{catalog?:{accountId?:string; target_info?:Record<string,Record<string,Entry>>}}>()
const model = defineModel<Record<string,any>>({required:true})
const search = ref('')
const forecast = ref<Preview>()
const previewError = ref('')
const entries = computed<Entry[]>(()=>Object.values(props.catalog?.target_info || {}).flatMap(group=>Object.values(group)))
const groups = [{name:'异象界域',id:'domain'},{name:'异象追猎',id:'hunter'},{name:'异象巡礼',id:'weekly'}]
const days = ['一','二','三','四','五','六','日']
const list = computed<FarmTarget[]>(()=>model.value.default_targets || [])
const cultivation = computed(()=>model.value.prefer_game_cultivation !== false)
const fallback = computed(()=>model.value.after_cultivation === 'list')
const weekly = computed(()=>model.value.weekly || {})
const materials = computed(()=>new Map(entries.value.flatMap(entry=>entry.materials.map(item=>[item.name,item] as const))))
const find = (t:FarmTarget)=>entries.value.find(e=>e.category===t.category && (e.name===t.target_name || e.aliases.includes(t.target_name || '') || (!t.target_name && ['coins','arc_exp','character_exp'].includes(t.category))))
const remainingOptions = computed(()=>entries.value.filter(e=>e.runnable && e.category!=='weekly').map(e=>({label:e.name,value:e.id})))
function matches(id:string){
  const term=search.value.trim().toLowerCase()
  return entries.value.filter(e=>(['weekly','hunter'].includes(e.category)?e.category:'domain')===id &&
    [e.name,e.entrance,...e.aliases,...e.materials.map(m=>m.name)].join(' ').toLowerCase().includes(term))
}
function add(e:Entry){
  if(e.runnable && list.value.length<20) model.value.default_targets=[...list.value,{category:e.category,target_name:e.name,stage:1,runs:1}]
}
function move(i:number,by:number){
  const rows=[...list.value]; const [row]=rows.splice(i,1);rows.splice(i+by,0,row!);model.value.default_targets=rows
}
function weekday(d:number){
  const current:number[]=weekly.value.weekdays ?? [1,2,3,4,5,6,7]
  setWeekly({weekdays:current.includes(d)?current.filter(i=>i!==d):[...current,d].sort()})
}
function setWeekly(values:Record<string,unknown>){
  model.value.weekly={...weekly.value,...values}
}
function setRemaining(id:string|null){
  const entry=entries.value.find(e=>e.id===id)
  model.value.remaining_target=entry?{category:entry.category,target_name:entry.name,stage:1,runs:1}:null
}
const icon=(id?:string)=>'/stamina-icons/'+(id||'material')+'.png'
const dateLabel=(value:number)=>new Date(value*1000).toLocaleString()
function fallbackIcon(event:Event){const img=event.target as HTMLImageElement;if(!img.src.endsWith('/material.png'))img.src=icon()}
watch(()=>[props.catalog?.accountId,JSON.stringify(model.value)],([id],_,cleanup)=>{
  forecast.value=undefined;previewError.value=''
  if(!id)return
  let active=true
  const timer=setTimeout(async()=>{
    try {
      const value=await api<Preview>('/accounts/'+id+'/stamina-preview','POST',model.value)
      if(active)forecast.value=value
    } catch {if(active)previewError.value='暂时无法读取账号预览'}
  },150)
  cleanup(()=>{active=false;clearTimeout(timer)})
},{immediate:true})
</script>
<template>
  <div class="stamina-settings">
    <div class="modes" aria-label="执行模式">
      <button v-for="(text,i) in ['按培养目标','固定副本清单']" :key="text" type="button" :aria-pressed="cultivation===(i===0)" @click="model.prefer_game_cultivation=i===0">{{text}}</button>
    </div>
    <section v-if="cultivation">
      <h3>{{forecast?.snapshot?.character || '培养角色待读取'}}</h3>
      <small v-if="forecast?.snapshot?.observed_at">最近观察 {{dateLabel(forecast.snapshot.observed_at)}}</small>
      <div v-for="gap in forecast?.snapshot?.materials" :key="gap.name" class="row">
        <img :src="icon(materials.get(gap.name)?.icon || gap.source?.category)" alt="" @error="fallbackIcon"><div><b>{{gap.name}}</b>　{{gap.owned}} / {{gap.needed}}　缺 {{Math.max(0,gap.needed-gap.owned)}}
        <small>{{gap.source?.target_name || '获取途径待适配'}} · {{gap.source_reason || gap.acquisition_text?.join('、') || '依据游戏内材料提示'}}</small></div>
      </div>
      <p v-if="!forecast?.snapshot?.materials?.length">{{forecast?.snapshot?.state==='empty'?'游戏内未设置培养目标':forecast?.snapshot?.state==='configured'?'最近一次完整读取未发现缺口':'缺口待读取'}}</p>
      <label>培养已满足、未设置或读不到缺口时
        <NSelect :value="model.after_cultivation || 'stop'" :options="[{label:'停止',value:'stop'},{label:'执行后备清单（未设置时刷推荐空幕）',value:'list'},{label:'刷培养推荐空幕',value:'console'}]" @update:value="v=>model.after_cultivation=v"/>
      </label>
    </section>
    <section v-if="!cultivation || fallback" class="columns">
      <div><h3>{{cultivation?'后备清单':'已选计划'}} · 按优先级</h3>
        <p v-if="weekly.targets?.length"><small>旧计划中的巡礼优先项 · {{weekly.targets.join('、')}}</small></p>
        <p v-if="!list.length">{{cultivation?'尚未添加后备副本（将自动刷取培养计划推荐空幕）':'尚未添加副本'}}</p>
        <div v-if="list.length" class="selected-scroll">
          <article v-for="(t,i) in list" :key="i">
            <div class="row"><img :src="icon(t.category)" alt="" @error="fallbackIcon"><b>{{find(t)?.name || t.target_name || ('旧位置 '+t.stage)}}</b></div>
            <div class="materials"><span v-for="item in find(t)?.materials" :key="item.id"><img :src="icon(item.icon)" alt="" @error="fallbackIcon">{{item.name}}</span></div>
            <small v-if="find(t)">{{find(t)?.stamina_cost}} 体力 / 份 · {{find(t)?.entrance}}</small>
            <small v-if="!find(t)">历史配置，对应目标待核对</small>
            <label>领奖份数<NInputNumber v-model:value="t.runs" :min="1" :max="50"/></label>
            <div class="actions"><NButton size="tiny" :disabled="!i" @click="move(i,-1)">上移</NButton><NButton size="tiny" :disabled="i+1===list.length" @click="move(i,1)">下移</NButton><NButton size="tiny" @click="model.default_targets=list.filter((_,j)=>j!==i)">移除</NButton></div>
          </article>
        </div>
      </div>
      <div><h3>可添加副本</h3><NInput v-model:value="search" clearable placeholder="搜索名称、材料或入口" :input-props="{'aria-label':'搜索副本名称、材料或入口'}"/>
        <div class="catalog-scroll">
          <details v-for="group in groups" :key="group.id" :open="!!search || group.id==='domain'"><summary>{{group.name}} · {{matches(group.id).length}}</summary>
            <div v-for="e in matches(group.id)" :key="e.id" class="row candidate">
              <img :src="icon(e.icon)" alt="" @error="fallbackIcon"><div><b>{{e.name}}</b>
                <div class="materials"><span v-for="item in e.materials" :key="item.id"><img :src="icon(item.icon)" alt="" @error="fallbackIcon">{{item.name}}</span></div>
                <small>{{e.stamina_cost}} 体力 / 份 · {{e.entrance}}</small></div>
              <NButton size="tiny" :disabled="!e.runnable || list.length>=20" :aria-label="'添加'+e.name" @click="add(e)">添加</NButton>
            </div>
          </details>
        </div>
      </div>
    </section>
    <div class="field-grid"><label>本次体力硬上限<NInputNumber v-model:value="model.stamina_budget" :min="0" :max="3000"/></label><label>至少保留体力<NInputNumber v-model:value="model.stamina_reserve" :min="0" :max="3000"/></label></div>
    <NCheckbox v-model:checked="model.prefer_double_claim">普通本允许双倍消耗领取两份</NCheckbox>
    <details><summary>巡礼 · 星期与次数</summary>
      <NCheckbox v-for="(day,i) in days" :key="day" :checked="(weekly.weekdays || [1,2,3,4,5,6,7]).includes(i+1)" @update:checked="weekday(i+1)">周{{day}}</NCheckbox>
      <div class="field-grid"><label>每周上限<NInputNumber :value="weekly.weekly_limit ?? 3" :min="0" :max="3" @update:value="v=>setWeekly({weekly_limit:v??3})"/></label><label>每轮上限<NInputNumber :value="weekly.max_rewards ?? 3" :min="1" :max="3" @update:value="v=>setWeekly({max_rewards:v??3})"/></label></div>
      <label v-if="weekly.targets?.length">已保存的优先巡礼<NSelect multiple :value="weekly.targets" :options="weekly.targets.map((s:string)=>({label:s,value:s}))" @update:value="v=>setWeekly({targets:v})"/></label>
    </details>
    <section class="forecast" aria-live="polite"><h3>执行预览</h3>
      <p><b>本次</b>　{{forecast?.current || previewError || '正在读取计划'}}</p><p><b>接着</b>　{{forecast?.next || '—'}}</p>
      <small v-if="forecast?.resources?.stamina?.observed_at">体力最近读数 {{forecast.resources.stamina.value ?? '待读取'}} · {{dateLabel(forecast.resources.stamina.observed_at)}}</small>
      <small v-if="forecast?.resources?.weekly_remaining?.observed_at">巡礼次数 {{forecast.resources.weekly_remaining.value ?? '本周待读取'}} · {{dateLabel(forecast.resources.weekly_remaining.observed_at)}}</small>
      <div v-for="(item,i) in forecast?.items" :key="i" class="row">
        <img :src="icon(item.icon)" alt="" @error="fallbackIcon">
        <div>{{item.name}} · 预计 {{item.planned_portions}} / {{item.portions}} 份<span v-if="item.planned_portions"> · {{item.cost}} 体力</span>
          <div class="materials"><span v-for="material in item.materials" :key="material.id"><img :src="icon(material.icon)" alt="" @error="fallbackIcon">{{material.name}}</span></div>
          <small v-if="item.status">{{item.status}}</small>
        </div>
      </div>
      <p><b>停止条件</b>　{{forecast?.stop || '—'}}</p>
    </section>
    <details><summary>高级设置</summary><CombatTeamSelect v-model="model.combat_team_slot"/>
      <label>清单额外上限<NInputNumber v-model:value="model.manual_stamina_limit" clearable :min="0" :max="3000"/></label>
      <NCheckbox v-model:checked="model.clear_remaining">完成份数后使用剩余额度</NCheckbox>
      <label v-if="model.clear_remaining">剩余目标<NSelect clearable :value="model.remaining_target ? find(model.remaining_target)?.id : null" placeholder="沿用清单末项" :options="remainingOptions" @update:value="setRemaining"/></label>
      <label>巡礼挑战方式<NSelect :value="weekly.mode || 'solo'" :options="[{label:'单人',value:'solo'},{label:'匹配',value:'matchmaking'}]" @update:value="v=>setWeekly({mode:v})"/></label>
    </details>
  </div>
</template>
<style scoped>
.stamina-settings{display:grid;gap:16px;container-type:inline-size}.modes{display:flex;gap:4px;background:var(--surface-muted);padding:4px;border-radius:8px}.modes button{flex:1;padding:10px;border:1px solid transparent;background:transparent;color:inherit;border-radius:6px;cursor:pointer}.modes button[aria-pressed=true]{background:var(--surface);border-color:var(--border);font-weight:700}.columns{display:grid;grid-template-columns:1fr 1fr;gap:16px}.columns>div{min-width:0}.stamina-settings h3{margin:0 0 8px}.stamina-settings label,.stamina-settings small{display:block}.stamina-settings small{color:var(--muted);line-height:1.6}.row,.actions{display:flex;align-items:center;gap:8px}.row img{width:28px;height:28px;flex:none}.row>div{flex:1;min-width:0}.candidate,article{padding:10px 0;border-bottom:1px solid var(--border)}.actions{margin-top:6px}.forecast{background:var(--surface-muted);padding:12px;border-radius:8px}.forecast p{margin:5px 0}summary{cursor:pointer;padding:8px 0;font-weight:600}@container(max-width:580px){.columns{grid-template-columns:1fr}}
.materials{display:flex;flex-wrap:wrap;gap:3px 8px;margin:4px 0;color:var(--muted);font-size:.85em}.materials span{display:inline-flex;align-items:center;gap:4px}.materials img{width:16px;height:16px;flex:none}.forecast .row{margin:8px 0}.candidate{align-items:flex-start}
.catalog-scroll{max-height:460px;overflow-y:auto;padding-right:8px;margin-top:8px;border:1px solid var(--border);border-radius:8px;padding-left:10px;background:var(--surface)}
.selected-scroll{max-height:500px;overflow-y:auto;padding-right:6px}
</style>
