<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NSelect } from 'naive-ui'
import DailyModuleActivity from './DailyModuleActivity.vue'
import { api, type Account, type AccountActivity, type RunSummary } from './api'

const props = defineProps<{accounts: Account[]; runs: RunSummary[]}>()
const emit = defineEmits<{run:[accountId:string,taskId:string];open:[runId:string]}>()
const selectedAccount = ref<string|null>(null), selectedWeek = ref<string|null>(null)
type Incentive = {value:number; capacity:number; observed_at:number; source:string; run_id:string}
const sources: Record<string,string> = {volleyball_hub:'排球入口', volleyball_placement:'排球周赛结算', heist_settlement:'粉爪撤离结算'}
type Statistics = Omit<AccountActivity,'resources'|'weeks'> & {weeks:(AccountActivity['weeks'][number]&{tycoon_incentive?:Incentive|null;combat_count:number;combat_successes:number;average_combat_seconds:number|null})[];cultivation:{observed_at:number;materials:{name:string;owned:number;needed:number}[]}|null}
const report = ref<Statistics|null>(null), loading = ref(false), error = ref('')
let request = 0
const accountOptions = computed(()=>props.accounts.map(account=>({label:account.name,value:account.id})))
const weekOptions = computed(()=>report.value?.weeks.map((week,index)=>({label:`${index===0?'本周 · ':''}${week.week_start} 起`,value:week.week_start}))||[])
const week = computed(()=>report.value?.weeks.find(item=>item.week_start===selectedWeek.value))
const incentive = computed(()=>week.value?.tycoon_incentive)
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
      <section class="panel weekly-activity">
        <div class="section-title"><h2>每周执行统计</h2><NSelect v-model:value="selectedWeek" :options="weekOptions" class="week-select" aria-label="统计周"/></div>
        <template v-if="week">
          <section class="incentive">
            <h3>大亨计划激励金</h3>
            <template v-if="incentive">
              <div class="amount"><strong>{{ incentive.value.toLocaleString('zh-CN') }}</strong> / {{ incentive.capacity.toLocaleString('zh-CN') }}</div>
              <progress :value="incentive.value" :max="incentive.capacity" aria-label="大亨计划激励金进度"/>
              <div class="observation"><span>{{ incentive.value === incentive.capacity ? '本期已达上限' : '距上限还差 ' + (incentive.capacity-incentive.value).toLocaleString('zh-CN') }}</span>
                <NButton text size="small" @click="emit('open',incentive.run_id)">{{ sources[incentive.source] ?? '游戏画面' }} · {{ dateTime(incentive.observed_at) }} ↗</NButton>
              </div>
            </template>
            <p v-else class="helper">所选周暂无激励金读数。</p>
          </section>
          <div class="weekly-totals">
            <div v-for="item in totals" :key="item.key"><span>{{item.label}}</span><strong>{{week.totals[item.key]}}<small>{{item.unit}}</small></strong></div>
            <div><span>战斗场次</span><strong>{{week.combat_count}}</strong></div>
            <div><span>成功战斗</span><strong>{{week.combat_successes}}</strong></div>
            <div><span>平均战斗时间</span><strong>{{week.average_combat_seconds??'—'}}<small v-if="week.average_combat_seconds!=null">秒</small></strong></div>
          </div>
          <details class="daily-totals"><summary>逐日资源消耗与领奖</summary>
            <div class="table-wrap"><table><thead><tr><th>游戏日期</th><th v-for="item in totals" :key="item.key">{{item.label}}</th></tr></thead>
              <tbody><tr v-for="day in week.days" :key="day.game_date"><td>{{day.game_date}}</td><td v-for="item in totals" :key="item.key">{{day[item.key]}}</td></tr></tbody>
            </table></div>
          </details>
          <DailyModuleActivity :days="week.days" :today="report.game_date"/>
        </template>
        <p class="helper summary-note">按 {{report.timezone}} 每日 {{String(report.refresh_hour).padStart(2,'0')}}:00 划分游戏日期，每周从周一开始。消耗与领奖按已确认回执累计。</p>
      </section>
      <section v-if="report.cultivation" class="panel cultivation">
        <div class="section-title"><h2>当天培养剩余情况</h2><small>{{dateTime(report.cultivation.observed_at)}}</small></div>
        <div class="table-wrap"><table><thead><tr><th>材料</th><th>剩余需要</th><th>状态</th></tr></thead>
          <tbody><tr v-for="material in report.cultivation.materials" :key="material.name"><td>{{material.name}}</td><td>{{Math.max(0,material.needed-material.owned)}}</td><td>{{material.owned>=material.needed?'已补齐':'仍有缺口'}}</td></tr></tbody>
        </table></div>
      </section>
    </template>
  </template>
</template>

<style scoped>
.empty-account{padding:60px}
.activity-toolbar,.observation{display:flex;align-items:end;gap:12px;flex-wrap:wrap}
.activity-toolbar label{width:min(100%,320px);font-size:13px;color:var(--muted)}
.activity-toolbar .n-select{margin-top:6px}
.activity-toolbar>p{flex-basis:100%;margin:0}
.weekly-activity,.cultivation{margin-top:18px}
.week-select{max-width:240px}
.weekly-activity .section-title{flex-wrap:wrap;gap:8px}
.incentive{margin:16px 0;padding:16px;border:1px solid var(--border);border-radius:10px}
.incentive h3,.incentive p{margin:0}
.incentive p,.amount{margin-top:8px}
.amount{color:var(--muted);font-variant-numeric:tabular-nums}
.amount strong{font-size:24px;color:var(--accent)}
.incentive progress{width:100%;height:8px;accent-color:var(--accent)}
.observation{justify-content:space-between;align-items:center;font-size:13px;gap:4px 12px}
.weekly-totals{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px 24px;margin:18px 0}
.weekly-totals span,.weekly-totals small{color:var(--muted);font-size:12px}
.weekly-totals strong{display:block;font-size:20px;font-variant-numeric:tabular-nums}
.weekly-totals small{font-weight:400;margin-left:4px}
.daily-totals summary{cursor:pointer;padding:8px 0;font-weight:600}
.daily-totals td:not(:first-child),.daily-totals th:not(:first-child){text-align:right}
.summary-note{margin:18px 0 0}
@media(max-width:600px){.weekly-totals{grid-template-columns:repeat(2,minmax(0,1fr))}.week-select{max-width:none;width:100%}}
</style>
