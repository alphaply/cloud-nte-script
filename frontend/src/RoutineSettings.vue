<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NCheckbox, NEmpty, NInput, NInputNumber, NSelect, NSwitch, NTag, useMessage } from 'naive-ui'
import { api, type Account, type Routine, type PlanResolution, type Task } from './api'
import TargetList from './TargetList.vue'
import CombatProfiles from './CombatProfiles.vue'
import CombatTeamSelect from './CombatTeamSelect.vue'
const props=defineProps<{accounts:Account[];tasks:Task[];running?:boolean}>()
const emit=defineEmits<{(e:'run',accountId:string,taskId:string):void;(e:'schedule',accountId:string):void}>()
type CombatPack=Routine['combat']['character_profiles']
type Catalog={target_names:Record<string,string[]>;target_coverage:{name:string;status:string;detail:string}[];target_info?:Record<string,any>;steps:Record<string,string>;categories:Record<string,string>;presets:{id:string;name:string;description:string}[];combat_profiles:CombatPack;default_combat_profile:Omit<CombatPack['profiles'][number],'character'>}
const message=useMessage(), accountId=ref<string|null>(null), config=ref<Routine|null>(null), saved=ref(''), preview=ref<PlanResolution|null>(null), catalog=ref<Catalog|null>(null), busy=ref(false)
const weekdays=['周一','周二','周三','周四','周五','周六','周日']
const options=computed(()=>props.accounts.map(a=>({label:a.name,value:a.id})))
const orderedSteps=computed(()=>config.value&&catalog.value?[...config.value.steps,...Object.keys(catalog.value.steps).filter(id=>!config.value!.steps.includes(id as Routine['steps'][number]))].filter(id=>id!=='weekly'):[])
const regularCategories=computed(()=>Object.fromEntries(Object.entries(catalog.value?.categories||{}).filter(([id])=>id!=='weekly')))
const weeklyOptions=computed(()=>[...new Set([...(catalog.value?.target_names.weekly||[]),...(config.value?.weekly.targets||[])])].map(value=>({value,label:value})))
const dirty=computed(()=>!!config.value&&JSON.stringify(config.value)!==saved.value)
const combatKeys=['attack','e','q','r','Shift','1','2','3','4'].map(value=>({value,label:({attack:'普通攻击',Shift:'闪避'} as Record<string,string>)[value]||value.toUpperCase()}))
const combatModes=[{value:'automatic',label:'自动排轴（识别技能、冷却与血量）'},{value:'sequence',label:'手工动作序列'}]
const unavailablePolicies=[{value:'configured_fallback',label:'跳过不可用目标，再尝试已配置的备用计划'},{value:'skip',label:'仅跳过，在当前计划内继续'}]
const weeklyModes=[{value:'solo',label:'单人挑战'},{value:'matchmaking',label:'匹配挑战'}]
let requestVersion=0
watch(()=>props.accounts,accounts=>{if(!accountId.value&&accounts.length)accountId.value=accounts[0]!.id},{immediate:true})
watch(accountId,async id=>{
  if(!id)return
  const version=++requestVersion;busy.value=true;config.value=null
  try{
    const [next,nextCatalog,nextPreview]=await Promise.all([api<Routine>(`/accounts/${id}/routine`),api<Catalog>('/routine/catalog'),api<PlanResolution>(`/accounts/${id}/routine/preview`)])
    if(version!==requestVersion)return
    config.value=next;saved.value=JSON.stringify(next);catalog.value=nextCatalog;preview.value=nextPreview
  }catch(error){message.error((error as Error).message)}finally{if(version===requestVersion)busy.value=false}
},{immediate:true})
async function save(){
  if(!config.value||!accountId.value||busy.value||props.running)return false
  busy.value=true
  try{const next={...config.value,gifts:config.value.gifts.map(gift=>({...gift,selection:'liked_normal',gift:'喜爱的普通礼物',template_png:'',skip_max_affection:true,prefer_batch:true}))};config.value=await api<Routine>(`/accounts/${accountId.value}/routine`,'PUT',next);saved.value=JSON.stringify(config.value);preview.value=await api<PlanResolution>(`/accounts/${accountId.value}/routine/preview`);message.success('账号日常配置已保存');return true}
  catch(error){message.error((error as Error).message);return false}finally{busy.value=false}
}
async function preset(id:string){if(!accountId.value)return;busy.value=true;try{config.value=await api<Routine>(`/accounts/${accountId.value}/routine/presets/${id}`,'POST');saved.value=JSON.stringify(config.value);preview.value=await api<PlanResolution>(`/accounts/${accountId.value}/routine/preview`);message.success('方案已应用，定时计划不会自动启用')}catch(error){message.error((error as Error).message)}finally{busy.value=false}}
function toggleStep(id:string,enabled:boolean){if(!config.value)return;const key=id as Routine['steps'][number];config.value.steps=enabled?[...config.value.steps,key]:config.value.steps.filter(item=>item!==key)}
function moveStep(index:number,offset:number){if(!config.value)return;const steps=[...config.value.steps];[steps[index],steps[index+offset]]=[steps[index+offset]!,steps[index]!];config.value.steps=steps}
function toggleDay(day:number,enabled:boolean){if(!config.value)return;if(enabled)config.value.weekday_targets[day]=[];else delete config.value.weekday_targets[day]}
function canRun(task:string){return props.tasks.some(item=>item.id===task)&&!busy.value&&!props.running&&!!props.accounts.find(a=>a.id===accountId.value&&a.enabled)}
async function run(task:string){if(!accountId.value||!canRun(task))return;if(dirty.value&&!(await save()))return;emit('run',accountId.value,task)}
</script>
<template>
  <NEmpty v-if="!accounts.length" description="先添加账号，再设置日常与体力安排"/>
  <div v-else class="routine-settings">
    <section class="panel routine-bar"><div><label class="field-label">配置账号</label><NSelect v-model:value="accountId" :options="options" :disabled="busy||dirty" style="width:250px;max-width:100%"/></div><div class="save-buttons"><NTag v-if="dirty" type="warning">有未保存的修改</NTag><NButton v-if="dirty" :disabled="busy" @click="config=JSON.parse(saved)">放弃修改</NButton><NButton type="primary" :disabled="!dirty||busy" :loading="busy" @click="save">保存配置</NButton></div></section>
    <template v-if="config&&catalog">
      <details class="preset-options"><summary>快速应用方案</summary><div class="preset-grid"><button v-for="item in catalog.presets" :key="item.id" class="preset" :disabled="busy||dirty" @click="preset(item.id)"><b>{{item.name}} <span>↗</span></b><small>{{item.description}}</small></button></div></details>
      <p v-if="dirty" class="helper">保存或放弃当前修改后，可以切换账号和应用一键方案。</p>
      <section class="panel"><div class="section-title"><h2>日常任务</h2><NButton secondary type="primary" :disabled="!canRun('daily_routine')" @click="run('daily_routine')">{{dirty?'保存并运行日常':'运行日常'}}</NButton></div>
        <p class="helper">勾选后按顺序执行；修改后可直接保存并运行。无需逐项创建任务。</p>
        <div class="step-list"><div v-for="step in orderedSteps" :key="step" class="step-option"><NCheckbox :checked="config.steps.includes(step as Routine['steps'][number])" @update:checked="toggleStep(step,$event)">{{catalog.steps[step]}}</NCheckbox><div v-if="config.steps.includes(step as Routine['steps'][number])"><NButton size="tiny" quaternary :disabled="config.steps.indexOf(step as Routine['steps'][number])===0" :aria-label="`上移${catalog.steps[step]}`" @click="moveStep(config.steps.indexOf(step as Routine['steps'][number]),-1)">↑</NButton><NButton size="tiny" quaternary :disabled="config.steps.indexOf(step as Routine['steps'][number])===config.steps.length-1" :aria-label="`下移${catalog.steps[step]}`" @click="moveStep(config.steps.indexOf(step as Routine['steps'][number]),1)">↓</NButton></div></div></div>
        <div class="routine-actions"><NButton :disabled="busy||dirty||running" @click="accountId&&emit('schedule',accountId)">设置自动运行</NButton><span class="helper">{{dirty?'保存后即可安排自动运行':'定时运行使用这份账号配置'}}</span></div>
        <details class="secondary-options"><summary>等待与异常处理</summary><NCheckbox v-model:checked="config.continue_on_step_failure">单项失败后继续其他日常</NCheckbox><div class="field-grid" style="margin-top:16px"><label>收菜单次等待（秒）<NInputNumber v-model:value="config.coffee_wait_seconds" :min="8" :max="180"/></label></div><p class="helper">默认等待营收报告 30 秒。登录或连接异常仍会停止；余额已减少时不重复领取。</p></details>
      </section>
      <section class="panel"><div class="section-title"><h2>体力与周本安排</h2><NButton secondary :disabled="!canRun('stamina_farm')" @click="run('stamina_farm')">只运行清体力</NButton></div>
        <div class="plan-modes"><NButton :type="!config.use_weekday_plan?'primary':'default'" @click="config.use_weekday_plan=false">常规安排</NButton><NButton :type="config.use_weekday_plan?'primary':'default'" @click="config.use_weekday_plan=true">按星期安排</NButton></div>
        <p class="helper">{{config.use_weekday_plan?'按今天的目标顺序执行，达到设置次数后进入下一项。可把周本加入任意一天；周本次数用完后继续后面的目标。':'先做下方周本，再补培养材料或刷默认副本。次数根据当前体力、保留体力和单次消耗自动计算。'}}</p>
        <div class="field-grid"><label>至少保留体力<NInputNumber v-model:value="config.stamina_reserve" :min="0" :max="3000"/></label><label>本轮消耗上限<NInputNumber v-model:value="config.stamina_budget" :min="0" :max="3000"/></label></div>
        <p class="helper">每次领奖前重新核对体力与剩余预算，不购买或补充体力。读取账号状态与培养进度由日常自动完成。</p>
        <template v-if="!config.use_weekday_plan">
          <div class="switch-line"><div><b>优先游戏内培养计划</b><p>有培养缺口时优先补足，培养完成后停止刷材料；未设置培养计划才刷默认副本。只剩周本材料且本周次数用完时，刷培养页推荐空幕。</p></div><NSwitch v-model:value="config.prefer_game_cultivation"/></div>
          <h3>周本优先</h3><NSelect v-model:value="config.weekly.targets" multiple filterable tag :options="weeklyOptions" placeholder="选择周本 Boss；未配置则跳过"/>
          <p class="helper">独立于培养计划，按目标顺序优先领奖。每次读取本周剩余次数，用完或目标不可用时继续培养与默认副本。</p>
          <h3>{{config.prefer_game_cultivation?'未设置培养计划时的默认副本':'默认副本'}}</h3><TargetList v-model="config.default_targets" :categories="regularCategories" :names="catalog.target_names" :target-info="catalog.target_info" automatic/>
          <p class="helper">优先刷列表中的第一个可用副本，直到剩余体力或预算不足。无需填写次数；要分配不同材料的次数，请切换「按星期安排」。</p>
        </template>
        <template v-else>
          <div class="weekday-list"><details v-for="(day,index) in weekdays" :key="day"><summary>{{day}} <span>{{Object.hasOwn(config.weekday_targets,index+1)?config.weekday_targets[index+1]?.length?'已配置目标':'休息日':'沿用默认'}}</span></summary><NCheckbox :checked="Object.hasOwn(config.weekday_targets,index+1)" @update:checked="value=>toggleDay(index+1,value)">为{{day}}单独安排</NCheckbox><TargetList v-if="Object.hasOwn(config.weekday_targets,index+1)" v-model="config.weekday_targets[index+1]!" :categories="catalog.categories" :names="catalog.target_names" :target-info="catalog.target_info"/></details></div>
          <p class="helper">启用某天后不添加目标，即为休息日；未单独安排的星期沿用下方默认列表。此模式按你编排的次数执行，不被培养计划或常规周本安排覆盖。</p>
          <h3>未单独安排日期的默认列表</h3><TargetList v-model="config.default_targets" :categories="catalog.categories" :names="catalog.target_names" :target-info="catalog.target_info"/>
        </template>
        <details class="secondary-options"><summary>周本挑战方式与异常处理</summary><div class="field-grid"><label>周本挑战方式<NSelect v-model:value="config.weekly.mode" :options="weeklyModes"/></label><label v-if="config.weekly.mode==='matchmaking'">匹配最长等待（秒）<NInputNumber v-model:value="config.weekly.matchmaking_timeout_seconds" :min="15" :max="600"/></label><label>本轮周本最多领奖次数<NInputNumber v-model:value="config.weekly.max_rewards" :min="1" :max="3"/></label></div>
          <p class="helper">周本次数以游戏内读取为准，跨周重新核对。匹配超时确认取消后继续其他目标。设置不能代替尚未完成的副本实测。</p>
          <label class="field-label" style="margin-top:16px">目标未解锁或不可用时<NSelect v-model:value="config.unavailable_target_policy" :options="unavailablePolicies"/></label>
          <p class="helper">明确不可用的目标本轮不再尝试。可在当前列表内继续，再按配置转到默认列表。休息日、培养已完成、读取失败和领奖结果不明时不会额外刷本。</p>
          <div class="field-grid"><label>游戏刷新小时<NInputNumber v-model:value="config.refresh_hour" :min="0" :max="23"/></label><label>计划时区<NInput v-model:value="config.timezone" placeholder="Asia/Shanghai"/></label></div>
        </details>
        <NAlert v-if="preview" type="info" style="margin:16px 0">已保存方案：{{preview.explanation}}。游戏日期 {{preview.game_date}}（{{weekdays[preview.weekday-1]}}）。</NAlert>
        <details class="coverage secondary-options"><summary>副本验证情况</summary><p class="helper">下拉框提供目标名称，不代表全部通过验收。除以下记录外，其余目标尚未实测。</p><div v-for="item in catalog.target_coverage" :key="item.name" class="coverage-item"><b>{{item.name}}</b><NTag size="small" :type="item.status==='完整领奖已实测'?'success':'warning'">{{item.status}}</NTag><p>{{item.detail}}</p></div><p class="helper">异象追猎当前启用音霸魔王的自动战斗与收容，其余追猎目标仍跳过。</p></details>
      </section>
      <section class="panel"><details><summary>羁遇赠礼 · {{config.gifts.length?`${config.gifts.length} 个优先角色${config.auto_gift_recipients?' · 补足 10 次':''}`:config.auto_gift_recipients?'自动补足 10 次':'未配置时跳过'}}</summary>
        <div class="section-title" style="margin-top:16px"><h2>赠礼目标</h2><NButton size="small" :disabled="config.gifts.length>=10" @click="config.gifts.push({character:'',gift:'喜爱的普通礼物',selection:'liked_normal',count:1,inventory_reserve:0,skip_max_affection:true,prefer_batch:true,template_png:''})">＋ 添加角色</NButton></div>
        <NCheckbox v-model:checked="config.auto_gift_recipients">指定角色优先，再为其他未满级角色补足每日 10 次</NCheckbox>
        <p class="helper">优先送喜爱的普通礼物，跳过好感度 10 级的角色。每人每天最多 3 份，全账号最多 10 份。</p>
        <div v-for="(gift,index) in config.gifts" :key="index" class="gift-row">
          <label>角色<NInput v-model:value="gift.character" placeholder="游戏内角色名称" :maxlength="40"/></label>
          <label>每日份数<NInputNumber v-model:value="gift.count" :min="1" :max="3"/></label><NButton quaternary type="error" @click="config.gifts.splice(index,1)">移除</NButton>
        </div>
        <p class="helper">不赠送不限次数或需要稀有确认的礼物。没有可用普通礼物时停止，并在运行结果中说明原因。</p>
      </details></section>
      <section class="panel"><details><summary>店长特供 · 都市活力 · {{config.city.stage_name}}</summary><div class="section-title" style="margin-top:16px"><h2>店长特供挂机</h2><NButton secondary :disabled="!canRun('city_vitality')" @click="run('city_vitality')">运行挂机</NButton></div><div class="field-grid"><label>目标关卡名称<NInput v-model:value="config.city.stage_name" placeholder="1-1" :maxlength="80"/></label><label>最多轮数<NInputNumber v-model:value="config.city.max_rounds" :min="1" :max="500"/></label><label>模块累计用时上限（分钟）<NInputNumber v-model:value="config.city.max_minutes" :min="1" :max="240"/></label></div><NCheckbox v-model:checked="config.city.afk_build_ready" style="margin-top:16px">启用店长 1-1 挂机</NCheckbox><NCheckbox v-model:checked="config.city.use_hammer">白藏和娜娜莉同队时连点锤子（请先确认均达 3 级）</NCheckbox><p class="helper">当前支持 1-1「新品练习 I」。助手自动前往一咖舍并核对挂机队。缺少完整可用组合时停止该模块。每轮重新核对关卡，达到三星即退出结算，活力耗尽或结果未确认时停止。运行时间包含导航与选人，开局前至少预留 3 分钟。</p></details></section>
      <section class="panel"><details><summary>自动排轴、闪避与复活</summary>
        <p class="helper">在游戏内配好队伍即可。自动战斗识别上场角色、技能和血量，使用内置档案安排出招与轮换；普通新角色使用通用策略。</p>
        <div class="field-grid">
          <CombatTeamSelect v-model="config.combat_team_slot"/>
          <label>战斗模式<NSelect v-model:value="config.combat.mode" :options="combatModes"/></label>
          <label>单场战斗超时（秒）<NInputNumber v-model:value="config.combat.timeout_seconds" :min="30" :max="1800"/></label>
          <label>清体力开局及倒下后传送恢复<NSwitch v-model:value="config.combat.revive_by_teleport"/></label>
          <label v-if="config.combat.mode==='automatic'">声音闪避与反击<NSwitch v-model:value="config.combat.auto_dodge"/></label>
        </div>
        <template v-if="config.combat.mode==='automatic'">
          <details class="combat-options"><summary>高级调整（通常无需修改）</summary><div class="field-grid">
            <label>最多恢复重试<NInputNumber v-model:value="config.combat.max_retries" :min="0" :max="3"/></label>
            <label>低血量换人比例（0–1）<NInputNumber v-model:value="config.combat.switch_health_ratio" :min="0.1" :max="0.8" :step="0.05"/></label>
          </div>
          <p class="helper">闪避依据受击掉血和配置间隔触发，尚不识别精准闪避提示。队友倒下或生命值过低时退出挑战，传送后确认全队可用，再按重试上限重新进入。即使重试次数用完，也会先尝试传送恢复。</p>
          <CombatProfiles :account-id="accountId || undefined" v-model:preferred-main-dps="config.combat.preferred_main_dps" v-model="config.combat.character_profiles" :builtin="catalog.combat_profiles" :defaults="catalog.default_combat_profile"/>
          </details>
        </template>
        <template v-else>
          <p class="helper">按下列顺序循环。保存过的旧动作序列继续使用此模式，可手动切换为自动排轴。</p>
          <div v-for="(action,index) in config.combat.actions" :key="index" class="combat-row"><NSelect v-model:value="action.key" :options="combatKeys"/><label>按住秒数<NInputNumber v-model:value="action.hold_seconds" :min="0.05" :max="2" :step="0.1"/></label><label>等待秒数<NInputNumber v-model:value="action.wait_seconds" :min="0.1" :max="5" :step="0.1"/></label><NButton quaternary type="error" :disabled="config.combat.actions.length===1" @click="config.combat.actions.splice(index,1)">移除</NButton></div>
          <NButton size="small" :disabled="config.combat.actions.length>=32" @click="config.combat.actions.push({key:'attack',hold_seconds:0.8,wait_seconds:0.3})">＋ 添加动作</NButton>
        </template>
      </details></section>
      <div v-if="dirty" class="save-bottom"><span>{{dirty?'修改尚未保存':'当前账号配置已保存'}} · 不会自动启用定时计划</span><NButton type="primary" :disabled="!dirty||busy" :loading="busy" @click="save">保存配置</NButton></div>
    </template>
  </div>
</template>
<style scoped>
.plan-modes{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}.gift-row{max-width:680px}.routine-settings h3{margin:24px 0 12px;font-size:15px}

.routine-settings{display:grid;gap:20px}.routine-bar{display:flex;justify-content:space-between;align-items:end;gap:16px}.save-buttons{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.field-label{display:block;font-size:12px;color:var(--muted);margin-bottom:8px}.preset-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.preset{background:var(--surface-muted);border:1px solid var(--border);border-radius:14px;padding:20px;text-align:left;color:var(--text);cursor:pointer}.preset:disabled{opacity:.5;cursor:default}.preset b{display:flex;justify-content:space-between;font-size:16px}.preset small{display:block;margin-top:8px;line-height:1.65;color:var(--muted)}.step-choices{display:flex;flex-wrap:wrap;gap:14px 24px}.routine-order{display:flex;flex-wrap:wrap;gap:10px;padding:18px 0;list-style-position:inside;counter-reset:step}.routine-order li{background:var(--surface-muted);border:1px solid var(--border);border-radius:8px;padding:6px 9px;display:flex;align-items:center;gap:5px;font-size:13px}.routine-order li:before{counter-increment:step;content:counter(step);color:var(--muted);margin-right:4px}.switch-line{display:flex;justify-content:space-between;gap:20px;align-items:center}.switch-line p{margin:6px 0 0;color:var(--muted);line-height:1.7;font-size:13px}.field-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}.field-grid label{display:grid;gap:7px;font-size:13px;color:var(--text-secondary)}.weekday-list{margin-top:16px}.weekday-list details{border-top:1px solid var(--border);padding:12px 0}.weekday-list summary{display:flex;justify-content:space-between;cursor:pointer;padding:6px 0;font-weight:600}.weekday-list summary span{font-size:12px;font-weight:400;color:var(--muted)}.weekday-list .target-list{margin:14px 0}.gift-row,.combat-row{display:grid;gap:10px;align-items:end;margin:12px 0}.gift-row{grid-template-columns:minmax(180px,1fr) 110px auto}.combat-row{grid-template-columns:1.3fr 1.6fr 120px auto}.combat-row label{display:grid;gap:5px;font-size:12px;color:var(--muted)}summary{cursor:pointer;font-weight:600}.save-bottom{position:sticky;bottom:12px;z-index:2;display:flex;gap:12px;justify-content:space-between;align-items:center;background:var(--savebar-bg);backdrop-filter:blur(10px);padding:14px 20px;border:1px solid var(--accent-border);border-radius:12px;box-shadow:var(--shadow-soft)}.save-bottom>span:first-child{font-size:12px;color:var(--warning-text);font-weight:500}.save-bottom .n-button--primary-type{color:#ffffff}
@media(max-width:1000px){.field-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.preset-grid{grid-template-columns:1fr}.gift-row,.combat-row{grid-template-columns:1fr 1fr}}
@media(max-width:600px){.routine-bar{align-items:stretch;flex-direction:column}.field-grid,.gift-row,.combat-row{grid-template-columns:1fr}.section-title{gap:12px;flex-wrap:wrap}.save-bottom{padding:12px}.save-bottom span{max-width:55%}}
</style>
<style scoped>.gift-row{padding:16px 0;border-bottom:1px solid var(--border)}.gift-row label{display:grid;gap:7px;font-size:12px;color:var(--muted);min-width:0}.gift-row>div{min-width:0}.gift-rules{grid-column:1/-1;display:flex;align-items:end;gap:18px;flex-wrap:wrap}.gift-rules label{max-width:180px}.gift-selection{display:flex;align-items:center;gap:10px;min-width:0;margin-top:10px}.gift-selection img{width:56px;height:56px;border-radius:6px;flex-shrink:0}.gift-selection>div{min-width:0;flex:1}</style>

<style scoped>.step-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.step-option{display:flex;justify-content:space-between;align-items:center;gap:8px;background:var(--surface-muted);border:1px solid var(--border);border-radius:8px;min-height:42px;padding:8px 10px}.step-option>div{display:flex}.routine-actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:18px}.routine-actions .helper{margin:0}.secondary-options{margin-top:22px;border-top:1px solid var(--border);padding-top:16px}.secondary-options>summary{margin-bottom:16px;color:var(--text-secondary);font-size:13px}.preset-options>summary{margin-bottom:12px;color:var(--muted);font-size:13px}.coverage-item{display:flex;gap:10px;flex-wrap:wrap;font-size:13px;margin:16px 0}.coverage-item p{flex-basis:100%;margin:0;color:var(--muted);line-height:1.7}@media(max-width:600px){.step-list{grid-template-columns:1fr}}</style>
