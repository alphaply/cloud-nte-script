<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NSelect, NTag } from 'naive-ui'
import { api, type Account, type AccountActivity, type Run } from './api'

const props = defineProps<{accounts: Account[]; runs: Run[]}>()
const emit = defineEmits<{run:[accountId:string,taskId:string];open:[runId:string]}>()
const selectedAccount = ref<string|null>(null), selectedWeek = ref<string|null>(null)
type Statistics = Omit<AccountActivity,'resources'|'weeks'> & {weeks:(AccountActivity['weeks'][number]&{combat_count:number;combat_successes:number;average_combat_seconds:number|null})[];cultivation:{observed_at:number;materials:{name:string;owned:number;needed:number}[]}|null}
const report = ref<Statistics|null>(null), loading = ref(false), error = ref('')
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
    const next=await api<Statistics>(`/accounts/${id}/statistics`)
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
watch(()=>props.runs.map(r=>r.id+':'+r.status).join(','),()=>void load())
onBeforeUnmount(()=>{request++})
</script>

<template>
  <NEmpty v-if="!accounts.length" description="添加账号后可查看资源与每周记录" class="empty-account"/>
  <template v-else>
    <section class="panel activity-toolbar">
      <label>账号<NSelect v-model:value="selectedAccount" :options="accountOptions"/></label>
      <div class="toolbar-buttons"><NButton :loading="loading" @click="load">刷新记录</NButton></div>
      <p class="helper">统计仅包含脚本已确认的资源消耗与执行结果。资源状态在任务执行时采样。</p>
    </section>
    <NAlert v-if="error" type="error" style="margin-top:16px">{{error}}</NAlert>
    <template v-if="report">
      <section v-if="report.cultivation" class="panel" style="margin:20px 0"><div class="section-title"><h2>当天培养剩余情况</h2><small>{{dateTime(report.cultivation.observed_at)}}</small></div><div class="table-wrap"><table><thead><tr><th>材料</th><th>剩余需要</th><th>状态</th></tr></thead><tbody><tr v-for="material in report.cultivation.materials" :key="material.name"><td>{{material.name}}</td><td>{{Math.max(0,material.needed-material.owned)}}</td><td>{{material.owned>=material.needed?'已补齐':'仍有缺口'}}</td></tr></tbody></table></div><p class="helper">本次执行的最后一次采样；手动培养后会在下次执行时更新。</p></section>
      <p v-else class="helper">当天尚无培养采样，执行培养清体力后展示剩余情况。</p>
      <section class="panel weekly-activity">
        <div class="section-title"><h2>每周确认记录</h2><NSelect v-model:value="selectedWeek" :options="weekOptions" class="week-select"/></div>
        <p class="helper">按 {{report.timezone}}、每日 {{String(report.refresh_hour).padStart(2,'0')}}:00 划分游戏日期；每周从周一开始。下次周刷新：{{dateTime(report.next_week_at)}}。</p>
        <template v-if="week"><div class="weekly-totals"><div><span>战斗场次</span><strong>{{week.combat_count}}</strong></div><div><span>成功战斗</span><strong>{{week.combat_successes}}</strong></div><div><span>平均战斗时间</span><strong>{{week.average_combat_seconds??'—'}}<small>秒</small></strong></div></div>
          <div class="weekly-totals"><div v-for="item in totals" :key="item.key"><span>{{item.label}}</span><strong>{{week.totals[item.key]}}<small>{{item.unit}}</small></strong></div></div>
          <div class="table-wrap"><table><thead><tr><th>游戏日期</th><th>体力消耗</th><th>副本领奖</th><th>其中周本</th><th>都市活力消耗</th><th>店长结算</th><th>赠礼份数</th></tr></thead><tbody><tr v-for="day in week.days" :key="day.game_date"><td>{{day.game_date}}</td><td>{{day.stamina_spent}}</td><td>{{day.stamina_claims}}</td><td>{{day.weekly_claims}}</td><td>{{day.vitality_spent}}</td><td>{{day.city_rounds}}</td><td>{{day.gifts_sent}}</td></tr></tbody></table></div>
          <template v-for="day in week.days" :key="'drops-'+day.game_date">
            <p v-if="Object.keys(day.material_drops || {}).length"><b>{{day.game_date}} 锄地实收</b>　<span v-for="(count,name) in day.material_drops" :key="name">{{name}} × {{count}}　</span></p>
          </template>
        </template>
        <p class="helper summary-note">只累计助手已确认的领奖、结算和赠礼事件。任务随后失败或中断，已确认部分仍计入；零活力测试不计收益。手动操作及旧版本缺失的事件不补估。</p>
      </section>
    </template>
  </template>
</template>

<style scoped>
.empty-account{padding:60px}.activity-toolbar{display:flex;align-items:end;gap:16px;flex-wrap:wrap}.activity-toolbar label{min-width:200px;flex:1;max-width:360px;font-size:12px;color:var(--muted)}.activity-toolbar .n-select{margin-top:8px}.toolbar-buttons{display:flex;gap:10px}.activity-toolbar>p{flex-basis:100%;margin:0}.resource-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-top:20px}.resource-heading{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px;flex-wrap:wrap}.resource-value{font-size:30px;font-weight:650;color:var(--accent);margin:16px 0 8px}.resource-value small{font-size:14px;font-weight:400;color:var(--muted)}.resource-card>small{display:block;color:var(--muted);font-size:11px;margin:8px 0}.resource-card>p:not(.resource-value){color:var(--muted);font-size:12px}.resource-note{margin:12px 0 20px}.week-select{max-width:240px}.weekly-activity .section-title{flex-wrap:wrap;margin-bottom:12px}.weekly-totals{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:16px;margin:24px 0}.weekly-totals span{font-size:12px;color:var(--muted)}.weekly-totals strong{display:block;font-size:25px;color:var(--accent);margin-top:8px}.weekly-totals small{font-size:11px;font-weight:400;margin-left:6px}.summary-note{margin-top:18px}
@media(max-width:1100px){.resource-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.weekly-totals{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:600px){.activity-toolbar label{max-width:none;width:100%}.toolbar-buttons{flex-wrap:wrap}.resource-grid{grid-template-columns:1fr}.weekly-totals{grid-template-columns:repeat(2,minmax(0,1fr))}.week-select{max-width:none;width:100%}}
</style>
