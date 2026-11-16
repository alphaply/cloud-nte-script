<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NCheckbox, NEmpty, NInput, NInputNumber, NSelect, NSwitch, NTag, useMessage } from 'naive-ui'
import { api, type Account, type Routine, type PlanResolution, type Task } from './api'
import TargetList from './TargetList.vue'
import GiftPicker from './GiftPicker.vue'
import CombatProfiles from './CombatProfiles.vue'
const props=defineProps<{accounts:Account[];tasks:Task[];running?:boolean}>()
const emit=defineEmits<{(e:'run',accountId:string,taskId:string):void;(e:'schedule',accountId:string):void}>()
type CombatPack=Routine['combat']['character_profiles']
type Catalog={target_names:Record<string,string[]>;target_coverage:{name:string;status:string;detail:string}[];steps:Record<string,string>;categories:Record<string,string>;presets:{id:string;name:string;description:string}[];combat_profiles:CombatPack;default_combat_profile:Omit<CombatPack['profiles'][number],'character'>}
const message=useMessage(), accountId=ref<string|null>(null), config=ref<Routine|null>(null), saved=ref(''), preview=ref<PlanResolution|null>(null), catalog=ref<Catalog|null>(null), busy=ref(false)
const weekdays=['周一','周二','周三','周四','周五','周六','周日']
const options=computed(()=>props.accounts.map(a=>({label:a.name,value:a.id})))
const orderedSteps=computed(()=>config.value&&catalog.value?[...config.value.steps,...Object.keys(catalog.value.steps).filter(id=>!config.value!.steps.includes(id as Routine['steps'][number]))]:[])
const weeklyOptions=computed(()=>[...new Set([...(catalog.value?.target_names.weekly||[]),...(config.value?.weekly.targets||[])])].map(value=>({value,label:value})))
const dirty=computed(()=>!!config.value&&JSON.stringify(config.value)!==saved.value)
const combatKeys=['attack','e','q','r','Shift','1','2','3','4'].map(value=>({value,label:({attack:'普通攻击',Shift:'闪避'} as Record<string,string>)[value]||value.toUpperCase()}))
const combatModes=[{value:'automatic',label:'自动排轴（识别技能、冷却与血量）'},{value:'sequence',label:'手工动作序列'}]
const unavailablePolicies=[{value:'configured_fallback',label:'跳过不可用目标，再尝试已配置的备用计划'},{value:'skip',label:'仅跳过，在当前计划内继续'}]
const weeklyModes=[{value:'solo',label:'单人挑战'},{value:'matchmaking',label:'匹配挑战'}]
const giftIndex=ref<number|null>(null)
const giftModes=[{value:'liked_normal',label:'自动选喜爱普通礼物（库存优先）'},{value:'manual',label:'使用指定礼物'}]
function openGift(index:number){if(!config.value?.gifts[index]?.character.trim()){message.error('请先填写游戏内角色名称');return}giftIndex.value=index}
function chooseGift(value:{character:string;gift:string;template_png:string}){const item=giftIndex.value===null?undefined:config.value?.gifts[giftIndex.value];if(item){item.character=value.character;item.template_png=value.template_png;if(!item.gift.trim()||item.gift==='喜爱的普通礼物')item.gift=value.gift}giftIndex.value=null}
let requestVersion=0
watch(()=>props.accounts,accounts=>{if(!accountId.value&&accounts.length)accountId.value=accounts[0]!.id},{immediate:true})
watch(accountId,async id=>{
  giftIndex.value=null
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
  try{config.value=await api<Routine>(`/accounts/${accountId.value}/routine`,'PUT',config.value);saved.value=JSON.stringify(config.value);preview.value=await api<PlanResolution>(`/accounts/${accountId.value}/routine/preview`);message.success('账号日常配置已保存');return true}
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
      <section class="panel"><div class="section-title"><h2>体力与培养计划</h2><NButton secondary :disabled="!canRun('stamina_farm')" @click="run('stamina_farm')">只运行清体力</NButton></div>
        <div class="switch-line"><div><b>优先游戏内培养计划</b><p>先补培养缺口；只剩周本材料且次数用完时刷推荐空幕。未设置培养计划时，使用下方副本安排。</p></div><NSwitch v-model:value="config.prefer_game_cultivation"/></div>
        <NAlert v-if="preview" type="info" style="margin:16px 0">已保存方案：{{preview.explanation}}。游戏日期 {{preview.game_date}}（{{weekdays[preview.weekday-1]}}）。</NAlert>
        <div class="field-grid"><label>本次体力消耗上限<NInputNumber v-model:value="config.stamina_budget" :min="0" :max="3000"/></label><label>至少保留体力<NInputNumber v-model:value="config.stamina_reserve" :min="0" :max="3000"/></label></div>
        <p class="helper">按确认的领奖次数记账，不自动购买或补充体力。</p>
        <NButton secondary :disabled="!canRun('cultivation_plan')" @click="run('cultivation_plan')">进游戏读取培养计划</NButton><h3>{{config.prefer_game_cultivation?'未设置培养计划时的副本':'要刷的副本'}}</h3><TargetList v-model="config.default_targets" :categories="catalog.categories" :names="catalog.target_names"/>
        <details class="secondary-options"><summary>按星期安排与更多设置</summary>        <div class="switch-line" style="margin-top:24px"><div><b>按星期分配体力</b><p>未设置的星期沿用默认副本；已启用但目标为空，表示当天休息。</p></div><NSwitch v-model:value="config.use_weekday_plan"/></div>
        <div v-if="config.use_weekday_plan" class="weekday-list"><details v-for="(day,index) in weekdays" :key="day"><summary>{{day}} <span>{{Object.hasOwn(config.weekday_targets,index+1)?config.weekday_targets[index+1]?.length?'已配置目标':'休息日':'沿用默认'}}</span></summary><NCheckbox :checked="Object.hasOwn(config.weekday_targets,index+1)" @update:checked="value=>toggleDay(index+1,value)">为{{day}}单独安排</NCheckbox><TargetList v-if="Object.hasOwn(config.weekday_targets,index+1)" v-model="config.weekday_targets[index+1]!" :categories="catalog.categories" :names="catalog.target_names"/></details></div>        <label class="field-label" style="margin-top:16px">目标未解锁或不可用时<NSelect v-model:value="config.unavailable_target_policy" :options="unavailablePolicies"/></label>
        <p class="helper">明确未解锁时本次不再尝试该目标。可按培养 → 星期 → 默认计划回退；周本继续其他配置目标。休息日、培养已完成、读取失败和领奖不明不会触发额外刷本。</p>
<div class="field-grid"><label>游戏刷新小时<NInputNumber v-model:value="config.refresh_hour" :min="0" :max="23"/></label><label>计划时区<NInput v-model:value="config.timezone" placeholder="Asia/Shanghai"/></label></div></details>
        <details class="coverage secondary-options"><summary>副本验证情况 · 仅两项已完整领奖实测</summary><p class="helper">下拉框提供目标名称，不代表全部通过验收。除以下记录外，其余目标尚未实测。</p><div v-for="item in catalog.target_coverage" :key="item.name" class="coverage-item"><b>{{item.name}}</b><NTag size="small" :type="item.status==='完整领奖已实测'?'success':'warning'">{{item.status}}</NTag><p>{{item.detail}}</p></div><p class="helper">异象追猎目前可保存目标，执行时会跳过；待收容领奖验证后再启用。</p></details>
      </section>
      <section class="panel"><details><summary>羁遇赠礼 · {{config.gifts.length?`${config.gifts.length} 个角色`:'未配置时跳过'}}</summary>
        <div class="section-title" style="margin-top:16px"><h2>赠礼目标</h2><NButton size="small" :disabled="config.gifts.length>=10" @click="config.gifts.push({character:'',gift:'喜爱的普通礼物',selection:'liked_normal',count:1,inventory_reserve:0,skip_max_affection:true,prefer_batch:true,template_png:''})">＋ 添加赠礼</NButton></div>
        <p class="helper">角色、好感度与次数由本地 OCR 判断，喜爱标记由本地图像识别。自动模式从首屏库存数量可读的喜爱普通礼物中选择，优先使用库存较多的一种；也可指定礼物。始终排除不限每日次数的特殊礼物。每个角色每日最多 3 份，总计最多 10 份，同日再次运行只补足配置数量。</p>
        <div v-for="(gift,index) in config.gifts" :key="index" class="gift-row">
          <label>角色<NInput v-model:value="gift.character" placeholder="游戏内角色名称" :maxlength="40"/></label>
          <div><label>选礼方式<NSelect v-model:value="gift.selection" :options="giftModes"/></label><div v-if="gift.selection==='manual'" class="gift-selection"><img v-if="gift.template_png" :src="`data:image/png;base64,${gift.template_png}`" alt="已选择的礼物"/><div><NInput v-model:value="gift.gift" placeholder="礼物备注（可修改）" :maxlength="60"/><NButton size="small" style="margin-top:6px" @click="openGift(index)">{{gift.template_png?'重新选择':'读取并选择礼物'}}</NButton></div></div></div>
          <label>每日份数<NInputNumber v-model:value="gift.count" :min="1" :max="3"/></label><NButton quaternary type="error" @click="config.gifts.splice(index,1)">移除</NButton>
          <div class="gift-rules"><label>至少保留库存<NInputNumber v-model:value="gift.inventory_reserve" :min="0" :max="99999"/></label><NCheckbox v-model:checked="gift.skip_max_affection">满好感度时跳过</NCheckbox><NCheckbox v-model:checked="gift.prefer_batch">多份时优先批量赠送</NCheckbox></div>
        </div>
        <p v-if="!config.gifts.length" class="helper">尚未配置赠礼目标，日常会跳过此项。</p>
        <p v-else class="helper">批量界面按目标好感等级自动配礼。助手只提交与所选普通礼物一致、份数和保留库存都符合设置的单种方案；其余情况逐份赠送。每批仍核对全账号及角色次数扣减，不使用不限次数礼物。</p>
        <GiftPicker v-if="giftIndex!==null&&accountId&&config.gifts[giftIndex]" :key="`${accountId}-${giftIndex}`" :account-id="accountId" :character="config.gifts[giftIndex]!.character" @close="giftIndex=null" @selected="chooseGift"/>
      </details></section>
      <section class="panel"><details><summary>异象巡礼周本 · {{config.weekly.targets.length?config.weekly.targets.join('、'):'未配置目标'}}</summary><div class="section-title" style="margin-top:16px"><h2>周本安排</h2><NButton secondary :disabled="!canRun('weekly_boss')" @click="run('weekly_boss')">运行周本</NButton></div><NSelect v-model:value="config.weekly.targets" multiple filterable tag :options="weeklyOptions" placeholder="选择 Boss 名称；按顺序轮换"/><div class="field-grid" style="margin-top:16px"><label>挑战方式<NSelect v-model:value="config.weekly.mode" :options="weeklyModes"/></label><label v-if="config.weekly.mode==='matchmaking'">匹配最长等待（秒）<NInputNumber v-model:value="config.weekly.matchmaking_timeout_seconds" :min="15" :max="600"/></label><label>每周开始运行日<NSelect v-model:value="config.weekly.start_weekday" :options="weekdays.map((label,index)=>({label,value:index+1}))"/></label><label>本次最多领奖次数<NInputNumber v-model:value="config.weekly.max_rewards" :min="1" :max="3"/></label></div><p class="helper">先读取剩余领奖次数与体力。匹配进入后仍会自动战斗；超时确认取消后跳过目标。未解锁目标不会反复传送，未配置可用目标时跳过此项。贵腐巢母仅单人通关已验证，周本领奖与其他 Boss 待实测。</p></details></section>
      <section class="panel"><details><summary>店长特供 · 都市活力 · {{config.city.stage_name}}</summary><div class="section-title" style="margin-top:16px"><h2>店长特供挂机</h2><NButton secondary :disabled="!canRun('city_vitality')" @click="run('city_vitality')">运行挂机</NButton></div><div class="field-grid"><label>目标关卡名称<NInput v-model:value="config.city.stage_name" placeholder="1-1" :maxlength="80"/></label><label>最多轮数<NInputNumber v-model:value="config.city.max_rounds" :min="1" :max="500"/></label><label>最长运行分钟<NInputNumber v-model:value="config.city.max_minutes" :min="1" :max="240"/></label></div><NCheckbox v-model:checked="config.city.afk_build_ready" style="margin-top:16px">已在游戏内配置店长特供挂机流派</NCheckbox><p class="helper">当前支持 1-1「新品练习 I」，雇员为白藏、海月，搭配早雾或娜娜莉。助手自动前往一咖舍，每轮重新核对关卡、等待达标并结算。活力耗尽或结果未确认时停止；不会自动更换雇员。运行时间包含导航，开局前至少预留 3 分钟。粉爪大劫案仍在评估。</p></details></section>
      <section class="panel"><details><summary>自动排轴、闪避与复活</summary>
        <p class="helper">在游戏内配好队伍即可。自动战斗识别上场角色、技能和血量，使用内置档案安排出招与轮换；普通新角色使用通用策略。</p>
        <div class="field-grid">
          <label>战斗模式<NSelect v-model:value="config.combat.mode" :options="combatModes"/></label>
          <label>单场战斗超时（秒）<NInputNumber v-model:value="config.combat.timeout_seconds" :min="30" :max="1800"/></label>
          <label>倒下后传送恢复<NSwitch v-model:value="config.combat.revive_by_teleport"/></label>
          <label v-if="config.combat.mode==='automatic'">自动闪避<NSwitch v-model:value="config.combat.auto_dodge"/></label>
        </div>
        <template v-if="config.combat.mode==='automatic'">
          <details class="combat-options"><summary>高级调整（通常无需修改）</summary><div class="field-grid">
            <label>最多恢复重试<NInputNumber v-model:value="config.combat.max_retries" :min="0" :max="3"/></label>
            <label>节奏闪避间隔（秒）<NInputNumber v-model:value="config.combat.dodge_interval_seconds" :disabled="!config.combat.auto_dodge" :min="1" :max="10" :step="0.5"/></label>
            <label>低血量换人比例（0–1）<NInputNumber v-model:value="config.combat.switch_health_ratio" :min="0.1" :max="0.8" :step="0.05"/></label>
          </div>
          <p class="helper">闪避依据受击掉血和配置间隔触发，尚不识别精准闪避提示。队友倒下或生命值过低时退出挑战，传送后确认全队可用，再按重试上限重新进入。即使重试次数用完，也会先尝试传送恢复。</p>
          <CombatProfiles v-model="config.combat.character_profiles" :builtin="catalog.combat_profiles" :defaults="catalog.default_combat_profile"/>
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
.routine-settings{display:grid;gap:20px}.routine-bar{display:flex;justify-content:space-between;align-items:end;gap:16px}.save-buttons{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.field-label{display:block;font-size:12px;color:#676e77;margin-bottom:8px}.preset-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.preset{background:#f3f5f8;border:1px solid #dce1e7;border-radius:14px;padding:20px;text-align:left;color:#273343;cursor:pointer}.preset:disabled{opacity:.5;cursor:default}.preset b{display:flex;justify-content:space-between;font-size:16px}.preset small{display:block;margin-top:8px;line-height:1.65;color:#656b74}.step-choices{display:flex;flex-wrap:wrap;gap:14px 24px}.routine-order{display:flex;flex-wrap:wrap;gap:10px;padding:18px 0;list-style-position:inside;counter-reset:step}.routine-order li{background:#f4f5f7;border-radius:8px;padding:6px 9px;display:flex;align-items:center;gap:5px;font-size:13px}.routine-order li:before{counter-increment:step;content:counter(step);color:#737a84;margin-right:4px}.switch-line{display:flex;justify-content:space-between;gap:20px;align-items:center}.switch-line p{margin:6px 0 0;color:#6a7078;line-height:1.7;font-size:13px}.field-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}.field-grid label{display:grid;gap:7px;font-size:13px;color:#636a73}.weekday-list{margin-top:16px}.weekday-list details{border-top:1px solid #e2e5e9;padding:12px 0}.weekday-list summary{display:flex;justify-content:space-between;cursor:pointer;padding:6px 0;font-weight:600}.weekday-list summary span{font-size:12px;font-weight:400;color:#747b84}.weekday-list .target-list{margin:14px 0}.gift-row,.combat-row{display:grid;grid-template-columns:1.3fr 1.6fr 120px auto;gap:10px;align-items:end;margin:12px 0}.combat-row label{display:grid;gap:5px;font-size:12px;color:#636a73}summary{cursor:pointer;font-weight:600}.save-bottom{position:sticky;bottom:12px;z-index:2;display:flex;gap:12px;justify-content:space-between;align-items:center;background:#fff;padding:14px 20px;border:1px solid #dce1e7;border-radius:12px;box-shadow:0 6px 20px #16263d20}.save-bottom span{font-size:12px;color:#6a7079}
@media(max-width:1000px){.field-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.preset-grid{grid-template-columns:1fr}.gift-row,.combat-row{grid-template-columns:1fr 1fr}}
@media(max-width:600px){.routine-bar{align-items:stretch;flex-direction:column}.field-grid,.gift-row,.combat-row{grid-template-columns:1fr}.section-title{gap:12px;flex-wrap:wrap}.save-bottom{padding:12px}.save-bottom span{max-width:55%}}
</style>
<style scoped>.gift-row{padding:16px 0;border-bottom:1px solid #e2e5e9}.gift-row label{display:grid;gap:7px;font-size:12px;color:#636a73;min-width:0}.gift-row>div{min-width:0}.gift-rules{grid-column:1/-1;display:flex;align-items:end;gap:18px;flex-wrap:wrap}.gift-rules label{max-width:180px}.gift-selection{display:flex;align-items:center;gap:10px;min-width:0;margin-top:10px}.gift-selection img{width:56px;height:56px;border-radius:6px;flex-shrink:0}.gift-selection>div{min-width:0;flex:1}</style>

<style scoped>.step-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.step-option{display:flex;justify-content:space-between;align-items:center;gap:8px;background:#f5f7fa;border:1px solid #e7ebf0;border-radius:8px;min-height:42px;padding:8px 10px}.step-option>div{display:flex}.routine-actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:18px}.routine-actions .helper{margin:0}.secondary-options{margin-top:22px;border-top:1px solid #e7ebf0;padding-top:16px}.secondary-options>summary{margin-bottom:16px;color:#59677a;font-size:13px}.preset-options>summary{margin-bottom:12px;color:#64748b;font-size:13px}.coverage-item{display:flex;gap:10px;flex-wrap:wrap;font-size:13px;margin:16px 0}.coverage-item p{flex-basis:100%;margin:0;color:#6a7078;line-height:1.7}@media(max-width:600px){.step-list{grid-template-columns:1fr}}</style>
