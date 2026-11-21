<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NCheckbox, NInput, NInputNumber, NSelect, NSwitch } from 'naive-ui'
import TargetList from './TargetList.vue'
import CombatTeamSelect from './CombatTeamSelect.vue'
import HeistConfigEditor from './modules/heist/HeistConfigEditor.vue'

const model = defineModel<Record<string, any>>({ required: true })
const props = defineProps<{ kind: string; catalog: any; help?: { summary: string; description: string } }>()
const regular = (categories: Record<string, string>) =>
  Object.fromEntries(Object.entries(categories).filter(([key]) => key !== 'weekly'))

const weeklyOptions = computed(() => {
  const infoMap = props.catalog?.target_info?.weekly || {}
  const list = props.catalog?.target_names?.weekly || []
  const saved = model.value?.weekly?.targets || []
  return [...new Set([...list, ...saved])].map((value: string) => {
    const meta = infoMap[value]
    const disabled = !!meta && meta.support_state !== 'verified'
    const suffix = meta ? (meta.support_state === 'verified' ? ' · 已验证' : ' · 待实测') : ''
    return { label: `${value}${suffix}`, value, disabled }
  })
})

function overworldMaterials(): string[] {
  const settings = model.value.overworld
  return [...new Set<string>([...(settings.materials || []), ...Object.keys(settings.material_targets || {})])]
}
function setOverworldMaterials(names: string[]) {
  const settings = model.value.overworld
  settings.materials = [...new Set(names.map(name => name.trim()).filter(Boolean))]
  settings.material_targets = Object.fromEntries(
    Object.entries(settings.material_targets || {}).filter(([name]) => settings.materials.includes(name))
  )
}
function setMaterialTarget(name: string, value: number | null) {
  const targets = { ...model.value.overworld.material_targets }
  if (value === null) delete targets[name]
  else targets[name] = value
  model.value.overworld.material_targets = targets
}
function addGift() {
  model.value.gifts.push({
    character: '',
    gift: '普通礼物',
    selection: 'liked_normal',
    count: 1,
    inventory_reserve: 0,
    skip_max_affection: true,
    prefer_batch: true,
    template_png: '',
  })
}
</script>
<template>
  <div class="module-parameters">
    <aside v-if="help" class="module-help"><b>{{ help.summary }}</b><p>{{ help.description }}</p></aside>
    <template v-if="kind==='cloud_check'">
      <NCheckbox v-model:checked="model.cloud.claim_daily">领取每日免费时长</NCheckbox>
      <NCheckbox v-model:checked="model.cloud.redeem_expiring">领取临期礼包</NCheckbox>
      <label v-if="model.cloud.redeem_expiring">领取几天内到期的礼包<NInputNumber v-model:value="model.cloud.expiry_days" :min="1" :max="30"/></label>
    </template>
    <template v-else-if="kind==='stamina'">
      <div class="flow-banner">
        <strong>执行顺序</strong>
        <span>① 周本（有次数时） → ② 游戏内培养缺口 → ③ 配置副本链路 → ④ 清空剩余体力</span>
      </div>
      <CombatTeamSelect v-model="model.combat_team_slot"/>
      <p class="helper">普通副本、周本和异象追猎共用该队号；留空时沿用游戏当前队伍。</p>
      <div class="switch-line">
        <div>
          <b>优先双倍领奖（推荐）</b>
          <p>体力充足、副本支持且仍需 ≥ 2 份奖励时，单次弹窗直接选双倍领奖（耗 80 体力计 2 份），不靠连打两遍凑数；仅计入实际扣除的体力。</p>
        </div>
        <NSwitch v-model:value="model.prefer_double_claim"/>
      </div>
      <div class="switch-line">
        <div>
          <b>优先游戏内培养计划</b>
          <p>先检查周本与游戏内养成缺口；缺口清完后，再按下方配置链路或清空剩余体力继续执行。</p>
        </div>
        <NSwitch v-model:value="model.prefer_game_cultivation"/>
      </div>
      <div class="field-grid">
        <label>保留体力<NInputNumber v-model:value="model.stamina_reserve" :min="0" :max="3000"/></label>
        <label v-if="model.prefer_game_cultivation">没有配置链路时<NSelect v-model:value="model.cultivation_fallback" :options="[{label:'刷培养页推荐空幕',value:'console'},{label:'保留剩余体力',value:'keep'}]"/></label>
      </div>
      <h3>{{ model.prefer_game_cultivation ? '培养处理完后的配置链路' : '本轮副本链路' }}</h3>
      <TargetList v-model="model.default_targets" :categories="catalog.categories" :names="catalog.target_names" :target-info="catalog.target_info"/>
      <details class="secondary-options">
        <summary>体力上限与清空剩余体力</summary>
        <label>配置链路体力上限（留空按份数执行）<NInputNumber v-model:value="model.manual_stamina_limit" clearable :min="0" :max="3000" placeholder="不限额外预算"/></label>
        <p class="helper">按顺序累计领奖份数；达到上限或剩余体力不足一次单倍领奖时安全停止。培养与清空剩余体力不受此上限限制。</p>
        <NCheckbox v-model:checked="model.clear_remaining">链路完成后继续清空剩余体力</NCheckbox>
        <template v-if="model.clear_remaining">
          <NCheckbox :checked="!!model.remaining_target" @update:checked="v=>model.remaining_target=v?{category:'coins',target_name:'硬币记',stage:1,runs:1}:null">单独指定剩余体力目标</NCheckbox>
          <TargetList v-if="model.remaining_target" :model-value="[model.remaining_target]" @update:model-value="v=>model.remaining_target=v[0]||null" :categories="regular(catalog.categories)" :names="catalog.target_names" :target-info="catalog.target_info" automatic/>
          <p class="helper">未单独指定时继续刷链路最后一个目标，直到不足一次领奖；保留体力始终生效。</p>
        </template>
      </details>
      <details class="secondary-options">
        <summary>周本安排</summary>
        <NSelect v-model:value="model.weekly.targets" multiple filterable :options="weeklyOptions" placeholder="培养无周本需求时使用的已验证周本"/>
        <div class="field-grid">
          <label>最多领奖<NInputNumber v-model:value="model.weekly.max_rewards" :min="1" :max="3"/></label>
          <label>挑战方式<NSelect v-model:value="model.weekly.mode" :options="[{label:'单人',value:'solo'},{label:'匹配',value:'matchmaking'}]"/></label>
        </div>
        <p class="helper">每次实时读取本周剩余次数，用完即转后续材料；当前 4 个周本尚在实测验证期，已保存配置继续兼容。</p>
      </details>
    </template>
    <template v-else-if="kind==='gifts'">
      <div v-for="(gift,i) in model.gifts" :key="i" class="gift-target">
        <NInput v-model:value="gift.character" placeholder="角色名称"/>
        <NInputNumber v-model:value="gift.count" :min="1" :max="3"/>
        <NButton text type="error" @click="model.gifts.splice(i,1)">移除</NButton>
      </div>
      <NButton size="small" :disabled="model.gifts.length>=10" @click="addGift">＋ 添加角色</NButton>
      <p class="helper">优先喜爱礼物，没有可用喜爱礼物时按列表顺序送普通礼物；遵守游戏中每人 3 份、全账号 10 份的每日限制。</p>
    </template>
    <label v-else-if="kind==='coffee'">领取等待上限（秒）<NInputNumber v-model:value="model.coffee_wait_seconds" :min="8" :max="180"/></label>
    <template v-else-if="kind==='city_vitality'">
      <NCheckbox v-model:checked="model.city.afk_build_ready">自动配置挂机队并营业</NCheckbox>
      <div class="field-grid">
        <label>关卡<NInput v-model:value="model.city.stage_name"/></label>
        <label>最多轮数<NInputNumber v-model:value="model.city.max_rounds" :min="1" :max="500"/></label>
        <label>模块累计用时上限（分钟）<NInputNumber v-model:value="model.city.max_minutes" :min="1" :max="240"/></label>
      </div>
      <NCheckbox v-model:checked="model.city.prefer_fast_team">优先尝试快速挂机队</NCheckbox>
      <p class="helper">当前适配 1-1，优先达芙蒂尔、安魂曲、海月，其次白藏、娜娜莉、海月。</p>
    </template>
    <template v-else-if="kind==='witch'">
      <label>占卜选择<NSelect v-model:value="model.witch.choice" :options="['战斗祝福','失传轶闻','寻宝线索'].map(v=>({label:v,value:v}))"/></label>
      <p class="helper">每个游戏日每项占卜执行一次，早晚清单共享领取记录。战斗祝福建议放在清体力之前。</p>
    </template>
    <HeistConfigEditor v-else-if="kind==='heist'" v-model="model.heist" :catalog="catalog"/>
    <template v-else-if="kind==='overworld'">
      <p class="helper">请先激活废弃演训场南侧电话亭，并在游戏内配置好支持智能驾驶的当前摩托车载具（召唤时不改动 1 号位与轮盘）。</p>
      <div class="field-grid">
        <label>指定编队（留空沿用当前队伍）<NInputNumber v-model:value="model.overworld.team_slot" clearable placeholder="当前队伍" :min="1" :max="10"/></label>
        <label>每游戏日最多巡逻圈数<NInputNumber v-model:value="model.overworld.max_rounds" :min="1" :max="50"/></label>
      </div>
      <details class="secondary-options">
        <summary>高级设置</summary>
        <label>模块累计用时上限（分钟）<NInputNumber v-model:value="model.overworld.max_minutes" :min="1" :max="240"/></label>
      </details>
      <label>关注的材料<NSelect :value="overworldMaterials()" multiple filterable tag :options="overworldMaterials().map(name=>({label:name,value:name}))" placeholder="输入材料名称，留空显示全部" @update:value="setOverworldMaterials"/></label>
      <div v-for="name in overworldMaterials()" :key="name" class="field-grid">
        <label>{{ name }} 的本轮数量目标<NInputNumber :value="model.overworld.material_targets?.[name] ?? null" clearable :min="1" :precision="0" placeholder="仅统计" @update:value="value=>setMaterialTarget(name,value)"/></label>
      </div>
      <p class="helper">填了数量的材料全部达标后，在当前战斗结束时收工。留空则巡完整条路线。</p>
    </template>
    <p v-else class="helper">按当前游戏状态处理；已经完成或没有可领取内容时正常跳过。</p>
    <p v-if="['city_vitality','heist','overworld'].includes(kind)" class="helper">同次执行的多轮共用模块时限，也受整个时段或清单的最长用时约束。</p>
  </div>
</template>
<style scoped>
.module-help{border-left:3px solid var(--accent);background:var(--accent-soft);padding:14px 16px;margin-bottom:18px;border-radius:0 8px 8px 0}.module-help b{font-size:13px;color:var(--text)}.module-help p{font-size:12px;line-height:1.8;color:var(--text-secondary);margin:6px 0 0}
.flow-banner{display:grid;gap:4px;padding:10px 14px;margin-bottom:16px;border:1px solid var(--border);background:var(--surface-muted);border-radius:8px;font-size:12px}
.flow-banner strong{color:var(--text);font-size:12px}.flow-banner span{color:var(--text-secondary);line-height:1.6}
.module-parameters{padding:16px 0 4px}.module-parameters h3{font-size:13px;margin:20px 0 10px;color:var(--text)}.gift-target{display:grid;grid-template-columns:minmax(140px,1fr) 130px 48px;gap:12px;margin-bottom:12px}.switch-line{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:14px 0}.switch-line p{font-size:12px;color:var(--muted);margin-top:4px;line-height:1.6}.module-parameters>label{display:block;font-size:12px;margin:12px 0;color:var(--text-secondary)}.field-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin:14px 0}.field-grid label{font-size:12px;color:var(--text-secondary)}.field-grid .n-input-number,.field-grid .n-select,.field-grid .n-input{margin-top:7px}.secondary-options{margin:18px 0}.secondary-options summary{font-size:13px;cursor:pointer;margin-bottom:12px;font-weight:500;color:var(--text-secondary)}@media(max-width:600px){.gift-target{grid-template-columns:1fr 90px 40px;gap:6px}}
</style>
