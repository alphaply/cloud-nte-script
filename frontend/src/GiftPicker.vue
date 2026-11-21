<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { NAlert, NButton, NModal, NSpin, NTag } from 'naive-ui'
import { api, statusLabels, type Run } from './api'

type Gift = {slot:number;quantity:number|null;special:boolean;liked?:boolean;template_png:string;daily_remaining:number|null;character_remaining:number|null}
const props=defineProps<{accountId:string;character:string}>()
const emit=defineEmits<{close:[];selected:[gift:{character:string;gift:string;template_png:string}]}>()
const run=ref<Run|null>(null), items=ref<Gift[]>([]), error=ref(''), starting=ref(false), capturedCharacter=ref(''), level=ref<number|null>(null)
let timer:ReturnType<typeof setTimeout>|undefined, disposed=false
const active=()=>!!run.value&&['queued','running'].includes(run.value.status)
async function poll(){
  if(disposed||!run.value)return
  try{
    const next=await api<Run>(`/runs/${run.value.id}`)
    if(disposed)return
    run.value=next
    if(['queued','running'].includes(next.status)){timer=setTimeout(poll,2000);return}
    const result=(next.result||{}) as {gifts?:Gift[];character?:string;affection_level?:number;message?:string}
    if(next.status==='succeeded'){
      items.value=result.gifts||[];capturedCharacter.value=result.character||props.character;level.value=result.affection_level??null
    }else error.value=result.message||`读取${statusLabels[next.status]||next.status}`
  }catch(e){if(!disposed){error.value=(e as Error).message;timer=setTimeout(poll,3000)}}
}
async function start(){
  starting.value=true;error.value='';items.value=[]
  try{
    const next=await api<Run>('/runs','POST',{account_id:props.accountId,task_id:'gift_inventory',params:{character:props.character.trim(),timeout_seconds:1200,queue_timeout_seconds:600,allow_paid_time:false}})
    run.value=next
    if(disposed){await api(`/runs/${next.id}/cancel`,'POST');return}
    await poll()
  }catch(e){if(!disposed)error.value=(e as Error).message}finally{starting.value=false}
}
function close(){emit('close')}
function choose(item:Gift){
  if(item.special)return
  emit('selected',{character:capturedCharacter.value,gift:'所选礼物',template_png:item.template_png})
}
onBeforeUnmount(()=>{disposed=true;clearTimeout(timer);if(active())void api(`/runs/${run.value!.id}/cancel`,'POST').catch(()=>{})})
</script>
<template>
  <NModal :show="true" preset="card" title="读取并选择礼物" :style="{width:'640px',maxWidth:'94vw'}" @update:show="value=>{if(!value)close()}">
    <p>为「{{character}}」读取当前持有的首屏礼物。读取会进入云游戏，不进行赠送。</p>
    <NAlert v-if="error" type="error" style="margin-bottom:16px">{{error}}</NAlert>
    <div v-if="active()||starting" class="scan-status"><NSpin size="small"/>{{run?statusLabels[run.status]:'正在提交'}} · 可在队列查看运行日志</div>
    <NButton v-if="!active()&&!starting" type="primary" @click="start">{{items.length?'重新读取':'开始读取'}}</NButton>
    <NAlert v-if="level===10" type="info" style="margin-top:16px">该角色当前好感度已满级，是否继续赠送由该角色的配置决定。</NAlert>
    <p v-if="items.length" class="gift-help">点击一种普通礼物加入配置。特殊礼物已禁用；保存账号配置后才会用于自动赠礼。</p>
    <div class="gift-options">
      <button v-for="item in items" :key="item.slot" :disabled="item.special" @click="choose(item)">
        <img :src="`data:image/png;base64,${item.template_png}`" alt="游戏内礼物图标"/>
        <span>{{item.quantity===null?'数量未完整显示':`持有 ${item.quantity}`}}</span><NTag v-if="item.liked" size="small" type="success">角色喜爱</NTag><NTag v-if="item.special" size="small">不限次数 · 不赠送</NTag><span v-else>选择此礼物</span>
      </button>
    </div>
    <template #footer><NButton @click="close">{{active()?'停止读取并关闭':'关闭'}}</NButton></template>
  </NModal>
</template>
<style scoped>
.scan-status{display:flex;align-items:center;gap:12px;margin:16px 0}.gift-help{color:var(--muted);font-size:13px;line-height:1.6}.gift-options{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-top:16px}.gift-options button{display:flex;align-items:center;flex-direction:column;gap:6px;border:1px solid var(--border);border-radius:10px;padding:8px;background:var(--surface-muted);cursor:pointer;color:var(--text)}.gift-options button:disabled{opacity:.5;cursor:default}.gift-options img{width:100%;max-width:96px;border-radius:6px}.gift-options span{font-size:12px}@media(max-width:600px){.gift-options{grid-template-columns:repeat(3,minmax(0,1fr))}}
</style>
<style scoped>.gift-options{max-height:50vh;overflow-y:auto}</style>
