<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { NButton, NCheckbox, NInput, NInputNumber, NSelect, NSwitch } from 'naive-ui'
import { api } from './api'
import AuctionSettings from './AuctionSettings.vue'
import VolleyballRoster from './VolleyballRoster.vue'
import HeistConfigEditor from './modules/heist/HeistConfigEditor.vue'

const StaminaConfigEditor = defineAsyncComponent(() => import('./modules/stamina/StaminaConfigEditor.vue'))
const model = defineModel<Record<string, any>>({ required: true })
const props = defineProps<{ kind: string; catalog: any; accountDefaults?: boolean; previewDay?: number; weeklyFocus?: boolean; help?: { summary: string; description: string } }>()
const policeTeams = ref<Record<number, string[]>>({})
watch(() => props.kind === 'overworld_v2' && props.catalog?.accountId, async (id, _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  policeTeams.value = {}
  if (!id) return
  try {
    const teams = await api<Record<number, string[]>>('/accounts/'+encodeURIComponent(id)+'/police-teams')
    if (current) policeTeams.value = teams
  } catch { /* A new account can always select by slot. */ }
}, { immediate: true })
const policeMembers = computed(() => policeTeams.value[model.value.overworld_v2?.team_slot] ?? [])
const policeSlots = computed(() => Array.from({length:4}, (_,i) => ({
  label: [`${i+1} 号位`, policeMembers.value[i]].filter(Boolean).join(' · '), value: i+1
})))
const policeTeamOptions = computed(() => [
  { label: model.value.overworld_v2?.has_canhong === false ? '默认（当前队伍）' : '默认（优先当前队伍）', value: 0 },
  ...Array.from({ length: 6 }, (_, i) => ({ label: `第 ${i + 1} 队`, value: i + 1 })),
])
const giftCount = computed(() => model.value.gifts?.reduce((total:number, gift:{count:number}) => total + (gift.count || 0), 0) || 0)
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
    <StaminaConfigEditor v-else-if="kind==='stamina'" v-model="model" :catalog="catalog" :preview-day="previewDay" :weekly-focus="weeklyFocus"/>
    <template v-else-if="kind==='gifts'">
      <div class="gift-heading">
        <strong>优先赠送</strong>
        <span>已安排 {{ giftCount }} / 10 份</span>
        <NButton size="small" :disabled="giftCount>=10 || model.gifts.length>=10" @click="addGift">＋ 添加角色</NButton>
      </div>
      <div v-for="(gift,i) in model.gifts" :key="i" class="gift-target">
        <NInput v-model:value="gift.character" placeholder="游戏内角色名称" :maxlength="40" :input-props="{'aria-label':'优先角色 '+(Number(i)+1)}"/>
        <NInputNumber v-model:value="gift.count" :min="1" :max="3" :precision="0" :aria-label="(gift.character||'角色')+' 赠送份数'"><template #suffix>份</template></NInputNumber>
        <NButton text type="error" @click="model.gifts.splice(i,1)">移除</NButton>
      </div>
      <div class="switch-line gift-fill">
        <div><strong>自动补足每日 10 次</strong>
          <p>{{ model.auto_gift_recipients ? '剩余次数分给其他未满级角色。' : model.gifts.length ? '仅赠送给上方角色，剩余次数保留。' : '未指定角色且已关闭自动补足，运行时将跳过赠礼。' }}</p>
        </div>
        <NSwitch v-model:value="model.auto_gift_recipients" aria-label="自动补足每日 10 次"/>
      </div>
      <p class="helper">好感度 10 级自动跳过，每人每天最多 3 份。优先送喜爱的普通礼物，没有可用礼物时停止并说明原因。</p>
    </template>
    <template v-else-if="kind==='bagel'">
      <p class="helper">发帖始终保留。互动默认只做点赞和收藏，关注与评论会增加运行时间，可按需打开。</p>
      <div class="bagel-options">
        <NCheckbox v-model:checked="model.bagel.like">点赞</NCheckbox>
        <NCheckbox v-model:checked="model.bagel.favorite">收藏</NCheckbox>
        <NCheckbox v-model:checked="model.bagel.follow">关注</NCheckbox>
        <NCheckbox v-model:checked="model.bagel.comment">评论</NCheckbox>
      </div>
    </template>
    <label v-else-if="kind==='coffee'">领取等待上限（秒）<NInputNumber v-model:value="model.coffee_wait_seconds" :min="8" :max="180"/></label>
    <AuctionSettings v-else-if="kind==='auction'" v-model="model.auction"/>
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
    <template v-else-if="kind==='volleyball'">
      <label>排球玩法<NSelect v-model:value="model.volleyball.mode" :options="[{label:'周常联赛',value:'weekly'},{label:'自动闯关',value:'challenge'},{label:'刷经验',value:'experience'}]"/></label>
      <template v-if="model.volleyball.mode==='challenge'">
        <label>结束条件<NSelect v-model:value="model.volleyball.limit" :options="[{label:'按结算局数',value:'matches'},{label:'按运行时长',value:'minutes'}]"/></label>
        <label v-if="model.volleyball.limit==='matches'">比赛局数<NInputNumber v-model:value="model.volleyball.matches" :min="1" :max="500"/></label>
        <label v-else>运行分钟数<NInputNumber v-model:value="model.volleyball.minutes" :min="1" :max="240"/></label>
      </template>
      <label v-if="model.volleyball.mode==='weekly'">周赛最多场数（留空打完赛程）<NInputNumber v-model:value="model.volleyball.weekly_matches" clearable :min="1" :max="100" placeholder="打完赛程"/></label>
      <p v-if="model.volleyball.mode==='weekly'" class="helper">每周安排一次，场数留空会自动打到本周最终名次。默认主控「零」、队友残虹。</p>
      <NCheckbox v-if="model.volleyball.mode==='weekly'" v-model:checked="model.volleyball.repeat_receive_pass">周赛连续接球和传球</NCheckbox>
      <NCheckbox v-if="model.volleyball.mode==='weekly'" v-model:checked="model.volleyball.upgrade_talent">周赛前自动提升参赛球员才能（消耗才能面包）</NCheckbox>
      <VolleyballRoster v-if="accountDefaults" v-model="model.volleyball.players" :account-id="catalog.accountId"/>
      <details v-else class="secondary-options">
        <summary>本次参赛球员（默认沿用账号阵容）</summary>
        <VolleyballRoster v-model="model.volleyball.override_players" :account-id="catalog.accountId" label="本次阵容，留空沿用账号设置"/>
      </details>
    </template>
    <template v-else-if="kind==='anomaly_chess'">
      <div class="field-grid">
        <label>玩法模式<NSelect v-model:value="model.anomaly_chess.mode" :options="[{label:'常规赛',value:'regular'},{label:'挑战赛',value:'challenge'},{label:'自动识别',value:'auto'}]"/></label>
        <label>构筑流派<NSelect v-model:value="model.anomaly_chess.archetype" :options="[{label:'分解者 · 最强之盾（默认）',value:'decomposer'},{label:'棉绒绒 · 一拳超人',value:'cotton_fluff'}]"/></label>
        <label>选择角色<NSelect v-model:value="model.anomaly_chess.character" :options="[{label:'按流派自动选择',value:'auto'},{label:'分解者',value:'分解者'},{label:'棉绒绒',value:'棉绒绒'}]"/></label>
        <label>目标对局数<NInputNumber v-model:value="model.anomaly_chess.max_matches" :min="1" :max="50" :precision="0"/></label>
      </div>
      <NCheckbox v-model:checked="model.anomaly_chess.claim_rewards">对局结束后自动检查并领取活动奖励</NCheckbox>
      <details class="secondary-options">
        <summary>高级控制与经济参数</summary>
        <div class="field-grid">
          <label>道具旋转方式<NSelect v-model:value="model.anomaly_chess.rotate_mode" :options="[{label:'拖拽中右键旋转（默认）',value:'right_click_mid_drag'},{label:'放下后点击旋转按钮（兼容降级）',value:'click_rotate_button'}]"/></label>
          <label>活动入口方式<NSelect v-model:value="model.anomaly_chess.entry_hotkey" :options="[{label:'F4 快捷键（失败回退手机）',value:'F4'},{label:'F3 快捷键（失败回退手机）',value:'F3'},{label:'直接从手机菜单打开',value:'phone'}]"/></label>
          <label>付费刷新保留金币<NInputNumber v-model:value="model.anomaly_chess.refresh_reserve_gold" :min="0" :max="50" :precision="0"/></label>
          <label>单场战斗等待上限（秒）<NInputNumber v-model:value="model.anomaly_chess.battle_timeout_seconds" :min="30" :max="600" :precision="0"/></label>
        </div>
        <NCheckbox v-model:checked="model.anomaly_chess.allow_paid_refresh">核心缺口较大时允许付费刷新商店</NCheckbox>
      </details>
    </template>
    <template v-else-if="kind==='witch'">
      <label>占卜选择<NSelect v-model:value="model.witch.choice" :options="['战斗祝福','失传轶闻','寻宝线索'].map(v=>({label:v,value:v}))"/></label>
      <p class="helper">每个游戏日每项占卜执行一次，早晚清单共享领取记录。战斗祝福建议放在清体力之前。</p>
    </template>
    <HeistConfigEditor v-else-if="kind==='heist'" v-model="model.heist" :catalog="catalog"/>
    <template v-else-if="kind==='overworld'">
      <p class="helper">请先激活废弃演训场南侧电话亭，并在游戏内配置好支持智能驾驶的当前摩托车载具（召唤时不改动 1 号位与轮盘）。</p>
      <div class="field-grid">
        <label>指定编队（留空沿用当前队伍）<NInputNumber v-model:value="model.overworld.team_slot" clearable placeholder="当前队伍" :min="1" :max="6"/></label>
        <label>每游戏日最多巡逻圈数<NInputNumber v-model:value="model.overworld.max_rounds" :min="1" :max="50"/></label>
      </div>
      <details class="secondary-options">
        <summary>高级设置</summary>
        <label>模块累计用时上限（分钟）<NInputNumber v-model:value="model.overworld.max_minutes" :min="1" :max="240"/></label>
      </details>
    </template>
    <template v-else-if="kind==='overworld_v2'">
      <label>启用残虹 <NSwitch aria-label="启用残虹" :value="model.overworld_v2.has_canhong !== false" @update:value="value => model.overworld_v2.has_canhong = value"/></label>
      <div class="field-grid">
        <label>使用队伍<NSelect :value="model.overworld_v2.team_slot ?? 0" :options="policeTeamOptions" @update:value="value => model.overworld_v2.team_slot = value || null"/></label>
        <label v-if="model.overworld_v2.has_canhong !== false">残虹号位<NSelect v-model:value="model.overworld_v2.canhong_slot" :options="policeSlots"/></label>
      </div>
      <p v-if="model.overworld_v2.has_canhong !== false" class="helper">{{ model.overworld_v2.team_slot ? '在所选队伍核对残虹号位后，使用隐身取车。' : '先核对当前队伍，再从其他预设中查找该号位的残虹。' }}</p>
      <p v-else class="helper">使用 {{ model.overworld_v2.field_member_slot || 1 }} 号位直接取车。可在高级设置更换号位。</p>
<label>每游戏日最多巡场次数<NInputNumber v-model:value="model.overworld_v2.max_rounds" clearable placeholder="沿用锄大地设置" :min="1" :max="50" :precision="0"/></label>
      <p class="helper">驾驶微调默认沿用系统或账号高级设置。</p>
      <details class="secondary-options">
        <summary>本次临时覆盖 · 驾驶参数</summary>
        <div class="field-grid">
          <label v-if="model.overworld_v2.has_canhong === false">直接取车号位<NSelect v-model:value="model.overworld_v2.field_member_slot" clearable placeholder="默认 1 号位" :options="policeSlots"/></label>
          <label>取车失败重试次数<NInputNumber v-model:value="model.overworld_v2.max_pickup_retries" :min="0" :max="2" :precision="0"/></label>
          <label>营地调时目标（小时）<NInputNumber v-model:value="model.overworld_v2.target_camp_hour" :min="0" :max="23"/></label>
          <label>低速油门脉宽（秒）<NInputNumber v-model:value="model.overworld_v2.cruise_throttle_sec" :min="0.05" :max="2.0" :step="0.02"/></label>
          <label>滑行间隔（秒）<NInputNumber v-model:value="model.overworld_v2.cruise_coast_sec" :min="0.05" :max="2.0" :step="0.02"/></label>
          <label>卡石倒车重试上限<NInputNumber v-model:value="model.overworld_v2.max_stuck_retries" :min="1" :max="10"/></label>
        </div>
        <p class="helper">每次取车重试都从南侧电话亭重新出发，默认最多重试 2 次。</p>
        <p class="helper">每次运行巡场一圈，当天已完成的圈数计入上限。</p>
      </details>
    </template>
    <p v-else class="helper">按当前游戏状态处理；已经完成或没有可领取内容时正常跳过。</p>
    <p v-if="['city_vitality','heist','overworld'].includes(kind)" class="helper">同次执行的多轮共用模块时限，也受整个时段或清单的最长用时约束。</p>
  </div>
</template>
<style scoped>
.gift-heading{display:flex;gap:12px;align-items:center;margin-bottom:16px;flex-wrap:wrap}
.bagel-options{display:flex;gap:18px;flex-wrap:wrap;padding:14px 16px;border:1px solid var(--border);border-radius:10px;background:var(--surface-muted)}
.gift-heading span{color:var(--muted);font-size:12px}
.gift-heading .n-button{margin-left:auto}
.gift-fill{padding:14px 16px;border:1px solid var(--border);border-radius:10px;background:var(--surface-muted)}
.gift-fill strong,.gift-heading strong{font-size:14px}
.gift-fill .n-switch{flex-shrink:0}
.gift-fill + .helper{line-height:1.8}

.module-help{border-left:3px solid var(--accent);background:var(--accent-soft);padding:14px 16px;margin-bottom:18px;border-radius:0 8px 8px 0}.module-help b{font-size:13px;color:var(--text)}.module-help p{font-size:12px;line-height:1.8;color:var(--text-secondary);margin:6px 0 0}
.flow-banner{display:grid;gap:4px;padding:10px 14px;margin-bottom:16px;border:1px solid var(--border);background:var(--surface-muted);border-radius:8px;font-size:12px}
.flow-banner strong{color:var(--text);font-size:12px}.flow-banner span{color:var(--text-secondary);line-height:1.6}
.module-parameters{padding:16px 0 4px}.module-parameters h3{font-size:13px;margin:20px 0 10px;color:var(--text)}.gift-target{display:grid;grid-template-columns:minmax(140px,1fr) 130px 48px;gap:12px;margin-bottom:12px}.switch-line{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:14px 0}.switch-line p{font-size:12px;color:var(--muted);margin-top:4px;line-height:1.6}.module-parameters>label{display:block;font-size:12px;margin:12px 0;color:var(--text-secondary)}.field-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin:14px 0}.field-grid label{font-size:12px;color:var(--text-secondary)}.field-grid .n-input-number,.field-grid .n-select,.field-grid .n-input{margin-top:7px}.secondary-options{margin:18px 0}.secondary-options summary{font-size:13px;cursor:pointer;margin-bottom:12px;font-weight:500;color:var(--text-secondary)}@media(max-width:600px){.gift-target{grid-template-columns:1fr 90px 40px;gap:6px}}
</style>
