<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NAlert, NButton, NInputNumber, NSelect, NSwitch, NTag, useMessage } from 'naive-ui'
import CombatProfiles from './CombatProfiles.vue'
import type { Catalog } from './profileStrategies'
import { api } from './api'
import { TIMEZONE_OPTIONS } from './theme'
import { cloneData } from './plans'

const props = defineProps<{ accountId?: string; section?: string; catalog: any }>()
const emit = defineEmits<{ saved: [] }>()
const message = useMessage()
const path = props.accountId ? '/accounts/' + props.accountId + '/advanced-settings' : '/settings/advanced'
type Group = 'execution'|'combat'|'stamina'|'overworld_v2'|'misc'
type Settings = Record<Group, Record<string, any>>
type Override = {mode:'inherit'|'custom';values?:Record<string,any>}
type View = {global_defaults:Settings; effective:Settings; override:Record<Group,Override>}
const names: Record<Group,string> = {
  execution:'执行与刷新', combat:'战斗与角色档案', stamina:'追猎与周本', overworld_v2:'锄大地 v2 驾驶微调', misc:'其他模块时限',
}
const groups = computed<Group[]>(()=> {
  if(props.accountId) return Object.keys(names) as Group[]
  if(props.section==='general') return ['execution']
  if(props.section==='strategy') return ['execution','combat']
  return ['stamina','overworld_v2','misc']
})
const form=ref<Settings>(), global=ref<Settings>(), overrides=ref<View['override']>()
const original=ref<Settings>()
const combatCatalog = ref<Catalog>()
const saving=ref(false), error=ref('')
const inherited=(key:Group)=>overrides.value?.[key].mode==='inherit'
function toggle(key:Group, custom:boolean) {
  if(!overrides.value || !global.value || !form.value)return
  overrides.value[key]={mode:custom?'custom':'inherit'}
  if(!custom)form.value[key]=cloneData(global.value[key])
}
function init(data:Settings|View) {
  if('effective' in data){
    global.value=data.global_defaults
    overrides.value=data.override
    original.value=cloneData(data.effective)
    form.value=data.effective
  } else form.value=data
}
async function load(){
  error.value=''
  try{init(await api<Settings|View>(path))}catch(e){error.value=(e as Error).message}
}
onMounted(load)
function groupBody(key:Group):Override{
  if(inherited(key))return {mode:'inherit'}
  const previous=overrides.value![key]
  const group=form.value![key]
  // Keep sparse overrides from legacy forms when editing another group.
  if(previous.values && JSON.stringify(original.value?.[key])===JSON.stringify(group))return previous
  return {mode:'custom',values:group}
}
async function save(){
  if(!form.value || saving.value)return
  saving.value=true
  error.value=''
  try {
    const body=overrides.value ? Object.fromEntries(groups.value.map(k=>[k,groupBody(k)])) : form.value
    init(await api<Settings|View>(path,'PUT',body))
    message.success(props.accountId?'本账号高级参数已保存':'全局默认已保存')
    emit('saved')
  }catch(e){error.value=(e as Error).message}finally{saving.value=false}
}
type NumericField=[key:string,label:string,min:number,max:number,step?:number]
const numeric:Partial<Record<Group,NumericField[]>>={
  combat:[['timeout_seconds','单场战斗上限（秒）',30,1800],['max_retries','重试上限',0,3],['switch_health_ratio','低血量换人比例（0.35 为 35%）',0.1,0.8,0.01],['dodge_interval_seconds','闪避间隔（秒）',1,10,0.1]],
  stamina:[['hunter_respawn_timeout_seconds','追猎连刷等待上限（秒）',10,120],['matchmaking_timeout_seconds','周本匹配超时（秒）',15,600]],
  overworld_v2:[['max_pickup_retries','取车重试次数',0,2],['target_camp_hour','营地调时目标（小时）',0,23],['cruise_throttle_sec','低速油门脉宽（秒）',0.05,2,0.01],['cruise_coast_sec','滑行间隔（秒）',0.05,2,0.01],['max_stuck_retries','卡石倒车重试上限',1,10],['field_member_slot','无残虹取车号位（留空为 1）',1,4]],
  misc:[['coffee_wait_seconds','咖啡等待上限（秒）',8,180],['overworld_max_minutes','锄大地 v1 时限（分钟）',1,240]],
}
</script>

<template>
  <div class="advanced-settings">
    <p class="helper">{{accountId?'切换为独立覆盖后可单独调试。恢复继承后，该组将随全局设置更新。':'修改将用于所有继承全局默认的账号。单账号调试请前往「账号设置 → 高级参数覆盖」。'}}</p>
    <NAlert v-if="error" type="error">{{error}} <NButton v-if="!form" text @click="load">重试</NButton></NAlert>
    <template v-if="form">
      <section v-for="key in groups" :key="key" class="panel" :class="{custom:accountId && !inherited(key)}">
        <div class="header">
          <h3>{{key==='execution' && !accountId ? (section==='general'?'时区与游戏日':'任务执行') : names[key]}}</h3>
          <NTag v-if="key === 'combat' && combatCatalog" size="small">
            {{ combatCatalog.source === 'remote' ? '同步目录' : '内置档案' }} · {{ combatCatalog.profiles.length }} 位角色
          </NTag>
          <template v-if="accountId">
            <NTag v-if="!inherited(key)" type="warning" size="small">已覆盖</NTag>
            <NButton size="small" :type="inherited(key)?'primary':'default'" secondary @click="toggle(key,false)">继承全局默认</NButton>
            <NButton size="small" :type="!inherited(key)?'primary':'default'" secondary @click="toggle(key,true)">本账号独立覆盖</NButton>
          </template>
        </div>
        <div class="fields">
          <template v-if="key==='execution'">
            <template v-if="accountId || section==='general'">
              <label>时区（IANA）<NSelect v-model:value="form.execution.timezone" :disabled="inherited(key)" filterable tag :options="TIMEZONE_OPTIONS"/></label>
              <label>游戏刷新小时<NInputNumber v-model:value="form.execution.refresh_hour" :disabled="inherited(key)" :min="0" :max="23" :precision="0"/></label>
            </template>
            <template v-if="accountId || section==='strategy'">
              <label>默认任务保护上限（分钟）<NInputNumber v-model:value="form.execution.default_timeout_minutes" :disabled="inherited(key)" :min="1" :max="420" :precision="0"/><small>默认 120 分钟。按时长挂机时，至少预留目标总时长加 30 分钟。</small></label>
              <label>单项失败后继续<NSwitch v-model:value="form.execution.continue_on_step_failure" :disabled="inherited(key)"/></label>
            </template>
          </template>
          <template v-if="key==='combat'">
            <label>战斗模式<NSelect v-model:value="form.combat.mode" :disabled="inherited(key)" :options="[{label:'自动',value:'automatic'},{label:'固定出招序列',value:'sequence'}]"/></label>
            <label>自动闪避<NSwitch v-model:value="form.combat.auto_dodge" :disabled="inherited(key)"/></label>
            <label>清体力开局及倒下后传送恢复<NSwitch v-model:value="form.combat.revive_by_teleport" :disabled="inherited(key)"/></label>
          </template>
          <template v-if="key==='stamina'">
            <label>周本挑战方式<NSelect v-model:value="form.stamina.weekly_mode" :disabled="inherited(key)" :options="[{label:'单人',value:'solo'},{label:'匹配',value:'matchmaking'}]"/></label>
            <label>目标不可用时<NSelect v-model:value="form.stamina.unavailable_target_policy" :disabled="inherited(key)" :options="[{label:'使用已配置的后备目标',value:'configured_fallback'},{label:'跳过',value:'skip'}]"/></label>
          </template>
          <label v-for="[field,label,min,max,step] in numeric[key]" :key="field">{{label}}
            <NInputNumber v-model:value="form[key][field]" :disabled="inherited(key)" :min="min" :max="max" :step="step||1" :precision="step?2:0" :clearable="field==='field_member_slot'"/>
            <small v-if="field==='hunter_respawn_timeout_seconds'">领奖后原地等待 Boss 刷新的最长秒数</small>
          </label>
        </div>
        <template v-if="key==='combat' && catalog">
          <CombatProfiles :account-id="accountId || undefined" :inherited="inherited(key)" :sequence="form.combat.mode === 'sequence'"
            v-model:preferred-main-dps="form.combat.preferred_main_dps" v-model="form.combat.character_profiles"
            :scope="accountId?'账号':'全局'" :builtin="catalog.combat_profiles" :defaults="catalog.default_combat_profile"
            @catalog-loaded="combatCatalog = $event"/>
        </template>
      </section>
      <div class="save"><NButton type="primary" :loading="saving" @click="save">{{accountId?'保存账号高级参数':'保存全局默认'}}</NButton></div>
    </template>
  </div>
</template>

<style scoped>
.advanced-settings{display:grid;gap:14px;min-width:0}
.header,.save{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.header h3{margin-right:auto}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:14px;margin:16px 0}
label{display:grid;align-content:start;gap:6px;min-width:0;font-size:13px}
small{color:var(--muted)}
.custom{border-color:var(--accent-border);box-shadow:inset 3px 0 var(--accent)}
.save{justify-content:flex-end;position:sticky;bottom:0;background:var(--surface);padding:10px;z-index:1}
</style>
