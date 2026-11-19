<script setup lang="ts">
import { NButton,NCheckbox,NInput,NInputNumber,NSelect,NSwitch } from 'naive-ui'
import TargetList from './TargetList.vue'
import CombatTeamSelect from './CombatTeamSelect.vue'
import { cloneData } from './plans'
const model=defineModel<Record<string,any>>({required:true})
defineProps<{kind:string;catalog:any;help?:{summary:string;description:string}}>()
const partySlots = [1, 2, 3, 4].map(value => ({value, label: value + ' 号位'}))
const heistMethods = [
  {value:'shift',label:'长按 Shift · 翳'},
  {value:'attack',label:'长按攻击 · 浔'},
  {value:'g',label:'点按 G · 残虹'},
]
function slotOptions(exclude?: number) {
  return partySlots.map(option => ({...option, disabled: option.value === exclude}))
}
function setFighter(index: number, value: number | null) {
  const slots: number[] = [...(model.value.heist.fighter_slots ?? [])]
  if (value === null) slots.splice(index, 1)
  else slots[index] = value
  model.value.heist.fighter_slots = slots
}
function applyHeistTeam(preset: Record<string, unknown>) {
  Object.assign(model.value.heist, cloneData(preset))
}
function setHeistRoute(route: 'B' | 'C') {
  const config = model.value.heist
  config.route = route
  if (route === 'C') config.avoid_method = 'g'
  else if (config.avoid_method === 'g') config.avoid_method = 'shift'
}
function setAvoider(slot: number | null) {
  model.value.heist.avoider_slot = slot
  model.value.heist.avoider = ''
}
const regular=(categories:Record<string,string>)=>Object.fromEntries(Object.entries(categories).filter(([key])=>key!=='weekly'))
function overworldMaterials(): string[] {
  const settings = model.value.overworld
  return [...new Set<string>([...(settings.materials || []), ...Object.keys(settings.material_targets || {})])]
}
function setOverworldMaterials(names: string[]) {
  const settings = model.value.overworld
  settings.materials = [...new Set(names.map(name=>name.trim()).filter(Boolean))]
  settings.material_targets = Object.fromEntries(Object.entries(settings.material_targets || {}).filter(([name])=>settings.materials.includes(name)))
}
function setMaterialTarget(name: string, value: number | null) {
  const targets = {...model.value.overworld.material_targets}
  if (value === null) delete targets[name]
  else targets[name] = value
  model.value.overworld.material_targets = targets
}
function addGift(){model.value.gifts.push({character:'',gift:'普通礼物',selection:'liked_normal',count:1,inventory_reserve:0,skip_max_affection:true,prefer_batch:true,template_png:''})}
</script>
<template>
  <div class="module-parameters"><aside v-if="help" class="module-help"><b>{{help.summary}}</b><p>{{help.description}}</p></aside>
    <template v-if="kind==='cloud_check'">
      <NCheckbox v-model:checked="model.cloud.claim_daily">领取每日免费时长</NCheckbox>
      <NCheckbox v-model:checked="model.cloud.redeem_expiring">领取临期礼包</NCheckbox>
      <label v-if="model.cloud.redeem_expiring">领取几天内到期的礼包<NInputNumber v-model:value="model.cloud.expiry_days" :min="1" :max="30"/></label>
    </template>
    <template v-else-if="kind==='stamina'">
      <CombatTeamSelect v-model="model.combat_team_slot"/>
      <p class="helper">普通副本、周本和异象追猎共用这个队号。留空时沿用游戏当前队伍。</p>
      <div class="switch-line"><div><b>优先游戏内培养计划</b><p>周本 → 培养材料 → 配置链路。培养阶段持续清理可用体力。</p></div><NSwitch v-model:value="model.prefer_game_cultivation"/></div>
      <div class="field-grid"><label>保留体力<NInputNumber v-model:value="model.stamina_reserve" :min="0" :max="3000"/></label><label v-if="model.prefer_game_cultivation">没有配置链路时<NSelect v-model:value="model.cultivation_fallback" :options="[{label:'刷培养页推荐空幕',value:'console'},{label:'保留剩余体力',value:'keep'}]"/></label></div>
      <h3>{{model.prefer_game_cultivation?'培养处理完后的配置链路':'本轮副本链路'}}</h3>
      <TargetList v-model="model.default_targets" :categories="catalog.categories" :names="catalog.target_names"/>
      <details class="secondary-options"><summary>体力上限与剩余体力</summary>
      <label>配置链路体力上限（留空按次数执行）<NInputNumber v-model:value="model.manual_stamina_limit" clearable :min="0" :max="3000" placeholder="不限额外预算"/></label>
      <p class="helper">按顺序执行各项次数，到达体力上限或体力不足时按实际完成数报告。培养优先和下方清空剩余体力不受此上限限制；晚上清单使用自己的参数。</p>
      <NCheckbox v-model:checked="model.clear_remaining">链路完成后继续清空剩余体力</NCheckbox>
      <template v-if="model.clear_remaining"><NCheckbox :checked="!!model.remaining_target" @update:checked="v=>model.remaining_target=v?{category:'coins',target_name:'硬币记',stage:1,runs:1}:null">单独指定剩余体力目标</NCheckbox><TargetList v-if="model.remaining_target" :model-value="[model.remaining_target]" @update:model-value="v=>model.remaining_target=v[0]||null" :categories="regular(catalog.categories)" :names="catalog.target_names"/><p class="helper">未单独指定时继续刷链路最后一个目标，直到不足一次领奖；保留体力仍生效。</p></template>
      </details><details class="secondary-options"><summary>周本安排</summary><NSelect v-model:value="model.weekly.targets" multiple filterable tag :options="(catalog.target_names.weekly||[]).map((v:string)=>({label:v,value:v}))" placeholder="培养没有周本需求时使用这些目标"/>
        <div class="field-grid"><label>最多领奖<NInputNumber v-model:value="model.weekly.max_rewards" :min="1" :max="3"/></label><label>挑战方式<NSelect v-model:value="model.weekly.mode" :options="[{label:'单人',value:'solo'},{label:'匹配',value:'matchmaking'}]"/></label></div><p class="helper">次数未知时读取，有次数才挑战；次数耗尽继续后续材料。</p></details>
    </template>
    <template v-else-if="kind==='gifts'">
      <div v-for="(gift,i) in model.gifts" :key="i" class="gift-target"><NInput v-model:value="gift.character" placeholder="角色名称"/><NInputNumber v-model:value="gift.count" :min="1" :max="3"/><NButton text type="error" @click="model.gifts.splice(i,1)">移除</NButton></div>
      <NButton size="small" :disabled="model.gifts.length>=10" @click="addGift">＋ 添加角色</NButton><p class="helper">优先喜爱礼物，没有可用喜爱礼物时按列表顺序送普通礼物。不会赠送不限次数礼物。每次执行按本模块数量赠送，并遵守游戏中每人 3 份、全账号 10 份的每日限制。</p>
    </template>
    <label v-else-if="kind==='coffee'">领取等待上限（秒）<NInputNumber v-model:value="model.coffee_wait_seconds" :min="8" :max="180"/></label>
    <template v-else-if="kind==='city_vitality'"><NCheckbox v-model:checked="model.city.afk_build_ready">自动配置挂机队并营业</NCheckbox><div class="field-grid"><label>关卡<NInput v-model:value="model.city.stage_name"/></label><label>最多轮数<NInputNumber v-model:value="model.city.max_rounds" :min="1" :max="500"/></label><label>模块累计用时上限（分钟）<NInputNumber v-model:value="model.city.max_minutes" :min="1" :max="240"/></label></div><NCheckbox v-model:checked="model.city.prefer_fast_team">优先尝试快速挂机队</NCheckbox><p class="helper">当前适配 1-1，优先达芙蒂尔、安魂曲、海月，其次白藏、娜娜莉、海月。后者实测营业约 17.5 秒三星；整轮约 39 秒，700 活力估算约 77 分钟。完整清理需同时调高轮数、模块时限和清单时限。</p></template>
    <template v-else-if="kind==='witch'"><label>占卜选择<NSelect v-model:value="model.witch.choice" :options="['战斗祝福','失传轶闻','寻宝线索'].map(v=>({label:v,value:v}))"/></label><p class="helper">每个游戏日每项占卜执行一次，早晚清单共享领取记录。战斗祝福建议放在清体力之前；佚闻和寻宝仅占卜，线索后续任务由玩家处理。</p></template>
    <template v-else-if="kind==='heist'">
      <aside v-if="catalog.heist_test_team" class="module-help">
        <b>第 1 队 B 路线测试配置</b><p>1 号翳长按 Shift 避战，3 号薄荷跑图。2 号浔和 4 号早雾接战，大厅开门时由早雾放 E 控场。</p>
        <NButton size="small" @click="applyHeistTeam(catalog.heist_test_team)">套用第 1 队测试配置</NButton>
      </aside>
      <div class="field-grid">
        <label>预设队伍<NInputNumber v-model:value="model.heist.team_slot" clearable :min="1" :max="10" placeholder="当前游戏队伍"/></label>
        <label>路线<NSelect :value="model.heist.route" :options="['B','C'].map(value=>({label:'路线 '+value,value}))" @update:value="setHeistRoute"/></label>
        <label>避战方式<NSelect v-model:value="model.heist.avoid_method" :options="heistMethods.map(method => ({...method, disabled: (method.value === 'g') !== (model.heist.route === 'C')}))"/></label>
        <label>避战位<NSelect :value="model.heist.avoider_slot" :clearable="model.heist.route === 'B'" :options="partySlots" :placeholder="model.heist.avoider || (model.heist.route === 'C' ? '选择残虹号位' : '可留空')" @update:value="setAvoider"/></label>
        <label>跑图位（薄荷）<NSelect v-model:value="model.heist.runner_slot" :options="partySlots" placeholder="按薄荷的名字定位"/></label>
        <template v-if="(model.heist.fighter_slots?.length ?? 0) <= 2">
          <label>第一战斗位<NSelect :value="model.heist.fighter_slots?.[0] ?? null" :clearable="model.heist.fighter_slots?.length === 2" :options="slotOptions(model.heist.fighter_slots?.[1])" placeholder="选择号位" @update:value="v=>setFighter(0,v)"/></label>
          <label>第二战斗位<NSelect :value="model.heist.fighter_slots?.[1] ?? null" clearable :disabled="!model.heist.fighter_slots?.length" :options="slotOptions(model.heist.fighter_slots?.[0])" placeholder="可选" @update:value="v=>setFighter(1,v)"/></label>
        </template>
        <label>最多轮数<NInputNumber v-model:value="model.heist.max_rounds" :min="1" :max="100"/></label>
        <label>所有挑战轮次累计用时上限（分钟）<NInputNumber v-model:value="model.heist.max_minutes" :min="1" :max="240"/></label>
      </div>
      <p v-if="model.heist.route==='B' && model.heist.avoid_method==='shift' && model.heist.avoider_slot" class="helper">大厅开门时优先由所选战斗位中的早雾放 E。若未选早雾，由编号最小的战斗位放 E。常规接战按配置顺序轮换，跳过生命过低的角色。</p>
      <p v-if="model.heist.route==='C'" class="helper">路线 C 使用残虹的 G 避战，请选择残虹所在号位。</p>
      <p v-if="model.heist.fighter_slots?.length > 2" class="helper">已保存的战斗顺序为 {{model.heist.fighter_slots.join(' → ')}} 号位。
        <NButton size="small" text @click="model.heist.fighter_slots=model.heist.fighter_slots.slice(0,2)">只保留前两个战斗位</NButton>
      </p>
      <p v-if="model.heist.fighter_slots==null && model.heist.fighters?.length" class="helper">当前按角色名选择战斗位（{{model.heist.fighters.join('、')}}）。选定号位后按号位执行。</p>
      <details class="secondary-options"><summary>镜头设置与队伍恢复</summary>
      <div class="switch-line"><div><b>运行前检查镜头设置</b><p>核对云游戏摄像机设置中的「移动镜头修正」为禁用，「按下锁定镜头回正」为启用。</p></div><NSwitch :value="model.heist.check_camera ?? true" @update:value="value=>model.heist.check_camera=value" aria-label="运行前检查镜头设置"/></div>
      <div class="switch-line"><div><b>结束后恢复原队伍</b><p>关闭后保留粉爪队伍，方便连续测试。</p></div><NSwitch :value="model.heist.restore_party ?? true" @update:value="value=>model.heist.restore_party=value" aria-label="结束后恢复原队伍"/></div>
      <p class="helper">确认结算并返回大世界后，记录方斯、爪爪币和藏品价值。</p>
      </details>
    </template>
    <template v-else-if="kind==='overworld'">
      <p class="helper">在背包快捷栏第一格装备支持智能驾驶的摩托车。出发前请激活废弃演训场南侧的电话亭。</p>
      <div class="field-grid">
        <label>预设队伍<NInputNumber v-model:value="model.overworld.team_slot" :min="1" :max="10"/></label>
        <label>每游戏日最多巡逻圈数<NInputNumber v-model:value="model.overworld.max_rounds" :min="1" :max="50"/></label>
      </div>
      <details class="secondary-options"><summary>高级设置</summary><label>模块累计用时上限（分钟）<NInputNumber v-model:value="model.overworld.max_minutes" :min="1" :max="240"/></label></details>
      <label>关注的材料<NSelect :value="overworldMaterials()" multiple filterable tag :options="overworldMaterials().map(name=>({label:name,value:name}))" placeholder="输入材料名称，留空显示全部" @update:value="setOverworldMaterials"/></label>
      <div v-for="name in overworldMaterials()" :key="name" class="field-grid">
        <label>{{name}} 的本轮数量目标<NInputNumber :value="model.overworld.material_targets?.[name] ?? null" clearable :min="1" :precision="0" placeholder="仅统计" @update:value="value=>setMaterialTarget(name,value)"/></label>
      </div>
      <p class="helper">填了数量的材料全部达标后，在当前战斗结束时收工。留空则巡完整条路线。</p>
    </template>
    <p v-else class="helper">按当前游戏状态处理；已经完成或没有可领取内容时正常跳过。</p>
    <p v-if="['city_vitality','heist','overworld'].includes(kind)" class="helper">同次执行的多轮共用模块时限，也受整个时段或清单的最长用时约束。</p>
  </div>
</template>
<style scoped>.module-help{border-left:3px solid #8caeda;background:#f0f5fc;padding:14px 16px;margin-bottom:20px;border-radius:0 8px 8px 0}.module-help b{font-size:13px;color:#426389}.module-help p{font-size:12px;line-height:1.9;color:#6c7e95;margin:8px 0 0}.module-parameters{padding:20px 0 4px}.module-parameters h3{font-size:13px;margin:20px 0 12px}.gift-target{display:grid;grid-template-columns:minmax(140px,1fr) 130px 48px;gap:12px;margin-bottom:12px}.switch-line{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:18px}.switch-line p{font-size:12px;color:#738099;margin-top:6px;line-height:1.6}.module-parameters>label{display:block;font-size:12px;margin:12px 0}.field-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin:14px 0}.field-grid label{font-size:12px;color:#5e6d82}.field-grid .n-input-number,.field-grid .n-select,.field-grid .n-input{margin-top:7px}.secondary-options{margin:18px 0}.secondary-options summary{font-size:13px;cursor:pointer;margin-bottom:14px}@media(max-width:600px){.gift-target{grid-template-columns:1fr 90px 40px;gap:6px}}</style>
