<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NSelect, NTag } from 'naive-ui'
import { api, type Account, type AccountActivity, type Run } from './api'

const props = defineProps<{accounts: Account[]; runs: Run[]}>()
const emit = defineEmits<{run:[accountId:string,taskId:string];open:[runId:string]}>()
const selectedAccount = ref<string|null>(null), selectedWeek = ref<string|null>(null)
const report = ref<AccountActivity|null>(null), loading = ref(false), error = ref('')
let request = 0
const accountOptions = computed(()=>props.accounts.map(account=>({label:account.name,value:account.id})))
const weekOptions = computed(()=>report.value?.weeks.map((week,index)=>({label:`${index===0?'本周 · ':''}${week.week_start} 起`,value:week.week_start}))||[])
const week = computed(()=>report.value?.weeks.find(item=>item.week_start===selectedWeek.value))
const runnable = computed(()=>props.accounts.some(account=>account.id===selectedAccount.value&&account.enabled)&&!props.runs.some(run=>run.account_id===selectedAccount.value&&['running','queued'].includes(run.status)))
const totals = [
  {key:'stamina_spent',label:'体力消耗',unit:'点'}, {key:'stamina_claims',label:'副本领奖',unit:'次'},
  {key:'weekly_claims',label:'其中周本领奖',unit:'次'}, {key:'vitality_spent',label:'都市活力消耗',unit:'点'},
  {key:'city_rounds',label:'店长结算',unit:'轮'}, {key:'gifts_sent',label:'羁遇赠礼',unit:'份'},
] as const
function dateTime(value:number|null){
  return value==null?'尚未读取':new Intl.DateTimeFormat('zh-CN',{timeZone:report.value?.timezone||'Asia/Shanghai',dateStyle:'short',timeStyle:'short',hour12:false}).format(new Date(value*1000))
}
async function load(){
  const id=selectedAccount.value, version=++request
  if(!id){report.value=null;return}
  loading.value=true
  try{
    const next=await api<AccountActivity>(`/accounts/${id}/activity`)
    if(version!==request)return
    report.value=next;error.value=''
    if(!next.weeks.some(item=>item.week_start===selectedWeek.value))selectedWeek.value=next.weeks[0]?.week_start||null
  }catch(e){if(version===request)error.value=(e as Error).message}
  finally{if(version===request)loading.value=false}
}
watch(()=>props.accounts.map(account=>account.id).join(','),()=>{
  if(!props.accounts.some(account=>account.id===selectedAccount.value))selectedAccount.value=props.accounts[0]?.id||null
},{immediate:true})
watch(selectedAccount,()=>{report.value=null;selectedWeek.value=null;void load()},{immediate:true})
const poll=setInterval(()=>void load(),15000)
onBeforeUnmount(()=>{clearInterval(poll);request++})
</script>

<template>
  <NEmpty v-if="!accounts.length" description="添加账号后可查看资源与每周记录" class="empty-account"/>
  <template v-else>
    <section class="panel activity-toolbar">
      <label>账号<NSelect v-model:value="selectedAccount" :options="accountOptions"/></label>
      <div class="toolbar-buttons"><NButton :loading="loading" @click="load">刷新记录</NButton><NButton type="primary" :disabled="!runnable" @click="selectedAccount&&emit('run',selectedAccount,'account_status')">进游戏读取状态</NButton></div>
      <p class="helper">日常任务也会自动记录读数。进游戏读取会占用云时长，不开战或领奖。</p>
    </section>
    <NAlert v-if="error" type="error" style="margin-top:16px">{{error}}</NAlert>
    <template v-if="report">
      <div class="resource-grid">
        <section v-for="item in report.resources" :key="item.resource" class="panel resource-card">
          <div class="resource-heading"><span>{{item.label}}</span><NTag v-if="item.needs_refresh" type="warning" size="small">刷新后待读取</NTag></div>
          <p class="resource-value">{{item.value==null?'待读取':item.value}}<small v-if="item.capacity!=null&&item.value!=null"> / {{item.capacity}}</small></p>
          <p v-if="item.needs_refresh">上期读数 {{item.last_value}} / {{item.capacity}}</p>
          <small>{{dateTime(item.observed_at)}}</small>
          <NButton v-if="item.run_id" text type="primary" size="small" @click="emit('open',item.run_id)">查看读取记录</NButton>
        </section>
      </div>
      <p class="helper resource-note">以上为最近一次实际读取，不推算体力恢复或游戏内手动操作。每日活跃度与周本次数跨过刷新点后需重新读取。</p>
      <section class="panel weekly-activity">
        <div class="section-title"><h2>每周确认记录</h2><NSelect v-model:value="selectedWeek" :options="weekOptions" class="week-select"/></div>
        <p class="helper">按 {{report.timezone}}、每日 {{String(report.refresh_hour).padStart(2,'0')}}:00 划分游戏日期；每周从周一开始。下次周刷新：{{dateTime(report.next_week_at)}}。</p>
        <template v-if="week">
          <div class="weekly-totals"><div v-for="item in totals" :key="item.key"><span>{{item.label}}</span><strong>{{week.totals[item.key]}}<small>{{item.unit}}</small></strong></div></div>
          <div class="table-wrap"><table><thead><tr><th>游戏日期</th><th>体力消耗</th><th>副本领奖</th><th>其中周本</th><th>都市活力消耗</th><th>店长结算</th><th>赠礼份数</th></tr></thead><tbody><tr v-for="day in week.days" :key="day.game_date"><td>{{day.game_date}}</td><td>{{day.stamina_spent}}</td><td>{{day.stamina_claims}}</td><td>{{day.weekly_claims}}</td><td>{{day.vitality_spent}}</td><td>{{day.city_rounds}}</td><td>{{day.gifts_sent}}</td></tr></tbody></table></div>
        </template>
        <p class="helper summary-note">只累计助手已确认的领奖、结算和赠礼事件。任务随后失败或中断，已确认部分仍计入；零活力测试不计收益。手动操作及旧版本缺失的事件不补估。</p>
      </section>
    </template>
  </template>
</template>

<style scoped>
.empty-account{padding:60px}.activity-toolbar{display:flex;align-items:end;gap:16px;flex-wrap:wrap}.activity-toolbar label{min-width:200px;flex:1;max-width:360px;font-size:12px;color:#65748a}.activity-toolbar .n-select{margin-top:8px}.toolbar-buttons{display:flex;gap:10px}.activity-toolbar>p{flex-basis:100%;margin:0}.resource-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-top:20px}.resource-heading{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px;flex-wrap:wrap}.resource-value{font-size:30px;font-weight:650;color:#284b7b;margin:16px 0 8px}.resource-value small{font-size:14px;font-weight:400;color:#7d8ba0}.resource-card>small{display:block;color:#7d8ba0;font-size:11px;margin:8px 0}.resource-card>p:not(.resource-value){color:#7d8ba0;font-size:12px}.resource-note{margin:12px 0 20px}.week-select{max-width:240px}.weekly-activity .section-title{flex-wrap:wrap;margin-bottom:12px}.weekly-totals{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:16px;margin:24px 0}.weekly-totals span{font-size:12px;color:#7d8ba0}.weekly-totals strong{display:block;font-size:25px;color:#284b7b;margin-top:8px}.weekly-totals small{font-size:11px;font-weight:400;margin-left:6px}.summary-note{margin-top:18px}
@media(max-width:1100px){.resource-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.weekly-totals{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:600px){.activity-toolbar label{max-width:none;width:100%}.toolbar-buttons{flex-wrap:wrap}.resource-grid{grid-template-columns:1fr}.weekly-totals{grid-template-columns:repeat(2,minmax(0,1fr))}.week-select{max-width:none;width:100%}}
</style>
