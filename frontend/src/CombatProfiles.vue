<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NInput, NInputNumber, NSelect, NSwitch, useMessage } from 'naive-ui'
import { api, type Routine } from './api'
type Pack=Routine['combat']['character_profiles']
type Profile=Pack['profiles'][number]
const props=defineProps<{modelValue:Pack;builtin:Pack;defaults:Omit<Profile,'character'>}>()
const emit=defineEmits<{(e:'update:modelValue',value:Pack):void}>()
const name=ref(''), file=ref<HTMLInputElement|null>(null), importing=ref(false), message=useMessage()
const roles=[{value:'balanced',label:'通用'},{value:'support',label:'辅助'},{value:'sub_dps',label:'副输出'},{value:'main_dps',label:'主输出'}]
const orders=[{value:'e,q',label:'E → Q'},{value:'q,e',label:'Q → E'},{value:'e',label:'仅 E'},{value:'q',label:'仅 Q'}]
function setOrder(profile:Profile,value:string){profile.skill_order=value.split(',') as ('e'|'q')[]}
function add(){
  const character=name.value.trim()==='明音'?'明音凛':name.value.trim()
  if(!character){message.error('请输入游戏内完整角色名');return}
  if(props.modelValue.profiles.some(p=>p.character===character)){message.error('此角色已有账号策略');return}
  const preset=props.builtin.profiles.find(p=>p.character===character)
  emit('update:modelValue',{...props.modelValue,profiles:[...props.modelValue.profiles,JSON.parse(JSON.stringify(preset||{...props.defaults,character}))]})
  name.value=''
}
async function importPack(event:Event){
  const input=event.target as HTMLInputElement, selected=input.files?.[0];input.value=''
  if(!selected)return
  if(selected.size>128*1024){message.error('策略文件最大 128 KB');return}
  importing.value=true
  try{
    const checked=await api<Pack>('/routine/combat-profiles/validate','POST',JSON.parse(await selected.text()))
    emit('update:modelValue',checked);message.success('档案已载入，请检查并保存账号配置')
  }catch(error){message.error((error as Error).message)}finally{importing.value=false}
}
function exportPack(){
  const blob=new Blob([JSON.stringify(props.modelValue,null,2)],{type:'application/json'}), url=URL.createObjectURL(blob)
  const link=document.createElement('a');link.href=url;link.download='cloud-nte-combat-profiles.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>
<template>
  <details class="profiles"><summary>队伍适配与角色档案</summary>
    <p class="helper">自动读取实际队伍，优先使用此账号的角色档案，再使用内置档案。未知角色使用通用技能策略，不保证特殊连招。新增档案无需重装程序，下次任务生效；全新机制可能仍需更新执行核心。</p>
    <div class="profile-toolbar">
      <NSelect v-model:value="name" filterable tag :options="builtin.profiles.map(p=>({value:p.character,label:p.character}))" placeholder="选择角色或输入新角色名"/>
      <NButton :disabled="modelValue.profiles.length>=100" @click="add">添加账号策略</NButton>
      <NButton :loading="importing" @click="file?.click()">导入 JSON</NButton><NButton @click="exportPack">导出 JSON</NButton>
      <input ref="file" type="file" accept="application/json,.json" hidden @change="importPack"/>
    </div>
    <p class="helper">内置资源版本 {{builtin.version}} · {{modelValue.profiles.length}} 个账号覆盖。导入只接受参数数据。</p>
    <label class="version">账号档案版本<NInput v-model:value="modelValue.version" :maxlength="80"/></label>
    <div v-for="(profile,index) in modelValue.profiles" :key="profile.character" class="profile-card">
      <div class="profile-title"><b>{{profile.character}}</b><NButton size="small" quaternary type="error" @click="emit('update:modelValue',{...modelValue,profiles:modelValue.profiles.filter((_,i)=>i!==index)})">移除覆盖</NButton></div>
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
    <p class="helper">驻场和动作等待期间仍持续观察；低血量换人、受击闪避和停止信号可以中断。角色名需与游戏内编队一致。</p>
  </details>
</template>
<style scoped>
.profiles{margin-top:20px;border-top:1px solid var(--border);padding-top:16px}.profiles summary{cursor:pointer;font-weight:600;color:var(--text-secondary)}.profile-toolbar{display:flex;gap:10px;flex-wrap:wrap}.profile-toolbar>.n-select{flex:1;min-width:180px}.version{display:grid;gap:7px;max-width:300px;font-size:13px}.profile-card{border:1px solid var(--border);border-radius:10px;padding:16px;margin-top:14px;background:var(--surface-muted)}.profile-title{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.profile-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.profile-grid label{display:grid;gap:7px;font-size:12px;color:var(--muted)}.timings{margin-top:14px}.timings .profile-grid{margin-top:14px}@media(max-width:1000px){.profile-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:600px){.profile-grid{grid-template-columns:1fr}.profile-toolbar>.n-select{flex-basis:100%}}
</style>
