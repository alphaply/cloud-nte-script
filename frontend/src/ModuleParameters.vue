<script setup lang="ts">
import { NButton,NCheckbox,NInput,NInputNumber,NSelect,NSwitch } from 'naive-ui'
import TargetList from './TargetList.vue'
import CombatTeamSelect from './CombatTeamSelect.vue'
const model=defineModel<Record<string,any>>({required:true})
defineProps<{kind:string;catalog:any;help?:{summary:string;description:string}}>()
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
    <template v-else-if="kind==='city_vitality'"><NCheckbox v-model:checked="model.city.afk_build_ready">自动配置挂机队并营业</NCheckbox><div class="field-grid"><label>关卡<NInput v-model:value="model.city.stage_name"/></label><label>最多轮数<NInputNumber v-model:value="model.city.max_rounds" :min="1" :max="500"/></label><label>运行上限（分钟）<NInputNumber v-model:value="model.city.max_minutes" :min="1" :max="240"/></label></div><NCheckbox v-model:checked="model.city.prefer_fast_team">优先尝试快速挂机队</NCheckbox><p class="helper">当前适配 1-1，优先达芙蒂尔、安魂曲、海月，其次白藏、娜娜莉、海月。后者实测营业约 17.5 秒三星；整轮约 39 秒，700 活力估算约 77 分钟。完整清理需同时调高轮数、模块时限和清单时限。</p></template>
    <template v-else-if="kind==='witch'"><label>占卜选择<NSelect v-model:value="model.witch.choice" :options="['战斗祝福','失传轶闻','寻宝线索'].map(v=>({label:v,value:v}))"/></label><p class="helper">每个游戏日每项占卜执行一次，早晚清单共享领取记录。战斗祝福建议放在清体力之前；佚闻和寻宝仅占卜，线索后续任务由玩家处理。</p></template>
    <template v-else-if="kind==='heist'">
      <aside class="module-help"><b>狗哥 B 路线配队要求</b><p>1 号位：翳（狗哥），长按 Shift 避战。<br/>2 号位：薄荷，负责跑图。<br/>3 号位：主角，负责战斗。<br/>4 号位：早雾，负责控怪和战斗。</p><p>先在游戏内按顺序保存预设队伍，再填写下方配置。战斗角色填主角的游戏内名字（例如 Ethan）和早雾；早雾是狗哥路线的必要角色。</p></aside>
      <div class="field-grid"><label>预设队伍<NInputNumber v-model:value="model.heist.team_slot" :min="1" :max="10"/></label><label>跑图角色<NInput v-model:value="model.heist.runner"/></label><label>避战角色<NInput v-model:value="model.heist.avoider"/></label><label>最多轮数<NInputNumber v-model:value="model.heist.max_rounds" :min="1" :max="100"/></label><label>运行上限（分钟）<NInputNumber v-model:value="model.heist.max_minutes" :min="1" :max="240"/></label></div>
      <label>战斗角色<NSelect v-model:value="model.heist.fighters" multiple filterable tag :options="[]" placeholder="主角的游戏内名字、早雾"/></label>
      <details class="secondary-options"><summary>镜头设置与队伍恢复</summary>
      <div class="switch-line"><div><b>运行前检查镜头设置</b><p>首次检查成功后按账号持久保存，后续任务自动复用；关闭后直接使用云端已有设置。</p></div><NSwitch :value="model.heist.check_camera ?? true" @update:value="value=>model.heist.check_camera=value" aria-label="运行前检查镜头设置"/></div>
      <p class="helper">游戏内设置 → 控制 → 摄像机设置：移动镜头修正设为「禁用」，按下锁定镜头回正设为「启用」。关闭检查不会更改这些设置。</p>
      <div class="switch-line"><div><b>结束后恢复原队伍</b><p>关闭后保留粉爪队伍，方便连续测试。</p></div><NSwitch :value="model.heist.restore_party ?? true" @update:value="value=>model.heist.restore_party=value" aria-label="结束后恢复原队伍"/></div>
      <p class="helper">狗哥 B 路线已完成浏览器实机搜刮和撤离。到达结算页并返回大世界后计入成功轮数，运行详情分别记录方斯收益、爪爪币和藏品价值。</p>
      <p class="helper">按路线指定的角色开门，第一部电梯优先避战，第二部电梯清怪。必经交互失败时保存现场并退出。角色倒地后可使用持有的复活道具，确认恢复后继续。</p>
      </details>
    </template>
    <template v-else-if="kind==='overworld'">
      <p class="helper">在背包快捷栏第一格装备支持智能驾驶的摩托车。出发前请激活废弃演训场南侧的电话亭。</p>
      <div class="field-grid">
        <label>预设队伍<NInputNumber v-model:value="model.overworld.team_slot" :min="1" :max="10"/></label>
        <label>每日最多轮数<NInputNumber v-model:value="model.overworld.max_rounds" :min="1" :max="50"/></label>
        <label>运行上限（分钟）<NInputNumber v-model:value="model.overworld.max_minutes" :min="1" :max="240"/></label>
      </div>
      <label>关注的材料<NSelect :value="overworldMaterials()" multiple filterable tag :options="overworldMaterials().map(name=>({label:name,value:name}))" placeholder="输入材料名称，留空显示全部" @update:value="setOverworldMaterials"/></label>
      <div v-for="name in overworldMaterials()" :key="name" class="field-grid">
        <label>{{name}} 的本轮数量目标<NInputNumber :value="model.overworld.material_targets?.[name] ?? null" clearable :min="1" :precision="0" placeholder="仅统计" @update:value="value=>setMaterialTarget(name,value)"/></label>
      </div>
      <p class="helper">填了数量的材料全部达标后，在当前战斗结束时收工。留空则巡完整条路线。</p>
    </template>
    <template v-else-if="kind==='weekly_safes'">
      <CombatTeamSelect v-model="model.combat_team_slot"/>
      <p class="helper">按账号补齐本周十箱，留空沿用游戏当前队伍。</p>
    </template>
    <p v-else class="helper">按当前游戏状态处理；已经完成或没有可领取内容时正常跳过。</p>
  </div>
</template>
<style scoped>.module-help{border-left:3px solid #8caeda;background:#f0f5fc;padding:14px 16px;margin-bottom:20px;border-radius:0 8px 8px 0}.module-help b{font-size:13px;color:#426389}.module-help p{font-size:12px;line-height:1.9;color:#6c7e95;margin:8px 0 0}.module-parameters{padding:20px 0 4px}.module-parameters h3{font-size:13px;margin:20px 0 12px}.gift-target{display:grid;grid-template-columns:minmax(140px,1fr) 130px 48px;gap:12px;margin-bottom:12px}.switch-line{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:18px}.switch-line p{font-size:12px;color:#738099;margin-top:6px;line-height:1.6}.module-parameters>label{display:block;font-size:12px;margin:12px 0}.field-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin:14px 0}.field-grid label{font-size:12px;color:#5e6d82}.field-grid .n-input-number,.field-grid .n-select,.field-grid .n-input{margin-top:7px}.secondary-options{margin:18px 0}.secondary-options summary{font-size:13px;cursor:pointer;margin-bottom:14px}@media(max-width:600px){.gift-target{grid-template-columns:1fr 90px 40px;gap:6px}}</style>
