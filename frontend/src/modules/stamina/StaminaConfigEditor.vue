<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { NButton, NCheckbox, NInputNumber, NSelect, NTag } from 'naive-ui'
import CombatTeamSelect from '../../CombatTeamSelect.vue'
import GuideLink from '../../GuideLink.vue'
import StaminaBalance from '../../StaminaBalance.vue'
import { staminaForAccount } from '../../staminaBalance'
import { guides } from '../../guides'
import { api, type FarmTarget } from '../../api'
import {
  fallbackStaminaIcon,
  lookupItemIcon,
  staminaIconUrl,
  type CatalogMaterial,
} from '../../staminaIcons'

import StaminaPicker from './StaminaPicker.vue'
import { addTarget, matchesTarget, type Entry } from './targets'
type Gap = { name: string; owned: number; needed: number; source?: FarmTarget; acquisition_text?: string[]; source_reason?: string }
type Reading = { value: number | null; observed_at: number | null }
type Preview = {
  estimate?: {upper_bound:boolean;spent:number;remaining:{value:number;capacity:number;label:string}}
  weekday: number
  confirmed_weekly: number
  weekly_pending?: boolean
  current: string
  next: string
  stop: string
  items: {
    name: string
    icon: string
    cost: number | null
    portions: number
    planned_portions: number
    pending?: boolean
    status: string | null
    materials: CatalogMaterial[]
  }[]
  snapshot?: { character?: string; observed_at: number; state: string; materials: Gap[] }
  resources?: Record<string, Reading>
}

const props = defineProps<{ previewDay?: number; weeklyFocus?: boolean; catalog?: { accountId?: string; target_info?: Record<string, Record<string, Entry>> } }>()
const model = defineModel<Record<string, any>>({ required: true })
const group = ref(props.weeklyFocus ? 'weekly' : 'all')
const expanded = ref(0)
const previewDay = ref<number | null>(props.previewDay ?? null)
const forecast = ref<Preview>()
const previewError = ref('')
const accountStamina = inject(staminaForAccount)

const entries = computed<Entry[]>(() =>
  Object.values(props.catalog?.target_info || {}).flatMap(group => Object.values(group)),
)
const days = ['一', '二', '三', '四', '五', '六', '日']
const list = computed<FarmTarget[]>(() => model.value.default_targets || [])
const cultivation = computed(() => model.value.prefer_game_cultivation !== false)
const fallback = computed(() => model.value.after_cultivation === 'list')
const weekly = computed(() => model.value.weekly || {})
const materials = computed(() => new Map(entries.value.flatMap(entry => entry.materials.map(item => [item.name, item] as const))))
const find = (t: FarmTarget) => entries.value.find(e => matchesTarget(e,t))
const showWeekly = computed(() => model.value.auto_weekly_first || cultivation.value || props.weeklyFocus ||
  weekly.value.targets?.length || list.value.some(t => t.category === 'weekly'))
const summary = computed(() => {
  const f = forecast.value
  if (!f || cultivation.value || model.value.auto_weekly_first || !f.items.length) return ''
  const used = f.items.reduce((sum,item) => sum + (item.cost ?? 0), 0)
  const balance = f.resources?.stamina?.value
  if (f.weekly_pending) return '巡礼次数待核对 · 后续用量待定'
  if (balance == null) return '按预算最多用 ' + used + ' · 体力待读取'
  return '按读数 ' + balance + ' 试算 · ' + (model.value.clear_remaining ? '加刷前' : '') + '用 ' + used + ' · 剩 ' + Math.max(0,balance-used)
})
function pickWeekly() {
  model.value.auto_weekly_first = false
  model.value.prefer_game_cultivation = false
  group.value = 'weekly'
}
const remainingOptions = computed(() =>
  entries.value.filter(e => e.runnable && e.category !== 'weekly').map(e => ({ label: e.name, value: e.id })),
)

function add(entry: Entry) {
  model.value.default_targets = addTarget(list.value, entry)
  expanded.value = list.value.findIndex(t => matchesTarget(entry,t))
}
function move(i: number, by: number) {
  const rows = [...list.value]
  const [row] = rows.splice(i, 1)
  rows.splice(i + by, 0, row!)
  model.value.default_targets = rows
  expanded.value = i + by
}
function remove(index: number) {
  model.value.default_targets = list.value.filter((_, i) => i !== index)
  expanded.value = Math.min(index, list.value.length - 1)
}
function weekday(d: number) {
  const current: number[] = weekly.value.weekdays ?? [1, 2, 3, 4, 5, 6, 7]
  setWeekly({ weekdays: current.includes(d) ? current.filter(i => i !== d) : [...current, d].sort() })
}
function setWeekly(values: Record<string, unknown>) {
  model.value.weekly = { ...weekly.value, ...values }
}
function setRemaining(id: string | null) {
  const entry = entries.value.find(e => e.id === id)
  model.value.remaining_target = entry ? { category: entry.category, target_name: entry.name, stage: 1, runs: 1 } : null
}
const icon = (id?: string) => staminaIconUrl(id)
const dateLabel = (value: number) => new Date(value * 1000).toLocaleString()

watch(
  () => [props.catalog?.accountId, JSON.stringify(model.value), previewDay.value] as const,
  ([id, , day], _, cleanup) => {
    forecast.value = undefined
    previewError.value = ''
    if (!id) return
    let active = true
    const timer = setTimeout(async () => {
      try {
        const path = '/accounts/' + id + '/stamina-preview' + (day ? '?weekday=' + day : '')
        const value = await api<Preview>(path, 'POST', model.value)
        if (active) forecast.value = value
      } catch {
        if (active) previewError.value = '暂时无法读取账号预览'
      }
    }, 150)
    cleanup(() => {
      active = false
      clearTimeout(timer)
    })
  },
  { immediate: true },
)
</script>

<template>
  <div class="stamina-settings">
    <div class="stamina-guides">
      <GuideLink :href="guides.stamina">清体力教程</GuideLink>
      <GuideLink :href="guides.team">查看配队教程</GuideLink>
    </div>
    <h3>① 选择刷取方式</h3>
    <div class="modes" aria-label="执行模式">
      <button v-for="(text, i) in ['跟随游戏内培养', '指定材料与关卡', '周本优先 · 随机']" :key="text" type="button" :aria-pressed="i === (model.auto_weekly_first ? 2 : cultivation ? 0 : 1)" @click="model.auto_weekly_first = i === 2; model.prefer_game_cultivation = i === 0">
        {{ text }}
      </button>
    </div>

    <h3>② 设定体力预算与保留量</h3>
    <div class="budget">
      <div class="field-grid">
        <label>本次最多用<NInputNumber v-model:value="model.stamina_budget" :min="0" :max="3000" :precision="0" :input-props="{ 'aria-label':'本次最多用' }"/></label>
        <label>至少保留体力<NInputNumber v-model:value="model.stamina_reserve" :min="0" :max="3000" :precision="0" :input-props="{ 'aria-label':'至少保留体力' }"/></label>
      </div>
      <div class="budget-result">
        <StaminaBalance v-if="catalog?.accountId" :reading="accountStamina?.(catalog.accountId)"/>
        <div aria-live="polite">
          <template v-if="forecast?.estimate">
            <strong>按读数 {{ forecast.resources?.stamina?.value }} 试算 · {{forecast.estimate.upper_bound?'最多消耗':'预计消耗'}} {{forecast.estimate.spent}} · {{forecast.estimate.upper_bound?'至少剩余':'剩余'}} {{forecast.estimate.remaining.value}}</strong>
            <small>{{forecast.estimate.upper_bound?'用足预算后':'执行后'}}，{{forecast.estimate.remaining.label}}</small>
          </template>
          <small v-else>{{ summary || '周本与普通本共用预算' }}</small>
        </div>
      </div>
    </div>
    <h3>③ 目标与执行预览</h3>
    <div v-if="model.auto_weekly_first || (weeklyFocus && cultivation)" class="mode-info">
      <p>{{ model.auto_weekly_first ? '运行时优先刷随机周本，剩余体力刷随机界域。' : '按培养缺口选择关卡，巡礼使用下方的星期和限额。' }}</p>
      <NButton size="small" secondary type="primary" @click="pickWeekly">改为指定周本和后续关卡</NButton>
    </div>
    <section v-if="cultivation && !model.auto_weekly_first" class="cultivation-box">
      <div class="cultivation-head">
        <h3>{{ forecast?.snapshot?.character || '培养角色待读取' }}</h3>
        <small v-if="forecast?.snapshot?.observed_at">最近观察 {{ dateLabel(forecast.snapshot.observed_at) }}</small>
      </div>
      <div v-if="forecast?.snapshot?.materials?.length" class="gap-list">
        <div v-for="gap in forecast.snapshot.materials" :key="gap.name" class="gap-item">
          <img class="item-thumb" :src="icon(materials.get(gap.name)?.icon || lookupItemIcon(gap.name) || gap.source?.category)" :alt="gap.name" @error="fallbackStaminaIcon" />
          <div class="gap-info">
            <div class="gap-title">
              <b>{{ gap.name }}</b>
              <NTag size="tiny" :bordered="false" :type="gap.owned >= gap.needed ? 'success' : 'warning'">
                {{ gap.owned >= gap.needed ? '已满足' : `缺 ${Math.max(0, gap.needed - gap.owned)}` }}
              </NTag>
              <span class="gap-ratio">{{ gap.owned }} / {{ gap.needed }}</span>
            </div>
            <small>{{ gap.source?.target_name || '获取途径待适配' }} · {{ gap.source_reason || gap.acquisition_text?.join('、') || '依据游戏内材料提示' }}</small>
          </div>
        </div>
      </div>
      <p v-else class="empty-note">
        {{ forecast?.snapshot?.state === 'empty' ? '游戏内未设置培养目标' : forecast?.snapshot?.state === 'configured' ? '最近一次完整读取未发现缺口' : '缺口待读取' }}
      </p>
      <label class="after-select">
        <span>培养已满足、未设置或读不到缺口时</span>
        <NSelect
          :value="model.after_cultivation || 'stop'"
          :options="[
            { label: '停止', value: 'stop' },
            { label: '执行后备清单（未设置时刷推荐空幕）', value: 'list' },
            { label: '刷培养推荐空幕', value: 'console' },
          ]"
          @update:value="v => (model.after_cultivation = v)"
        />
      </label>
    </section>

    <section v-if="!model.auto_weekly_first && (!cultivation || fallback)" class="columns">
      <div class="col-box">
        <h3>{{ cultivation ? '后备清单' : '已选计划' }} · 按优先级</h3>
        <p v-if="weekly.targets?.length"><small>旧计划中的巡礼优先项 · {{ weekly.targets.join('、') }}</small></p>
        <p v-if="!list.length" class="empty-note">{{ cultivation ? '尚未添加后备副本（将自动刷取培养计划推荐空幕）' : '搜索材料或关卡，添加后按顺序执行' }}</p>
        <div v-if="list.length" class="selected-scroll">
          <article v-for="(t, i) in list" :key="i + t.category + t.target_name" class="selected-card" :class="{ folded:expanded !== i }">
            <div class="row">
              <img class="dungeon-thumb" :src="icon(find(t)?.icon || t.category)" :alt="find(t)?.name || t.target_name || ''" @error="fallbackStaminaIcon" />
              <div class="entry-main">
                <div class="entry-title">
                  <b>{{ find(t)?.name || t.target_name || '旧位置 ' + t.stage }}</b>
                  <span v-if="find(t)" class="cost-badge">{{ find(t)?.stamina_cost }} 体力</span>
                </div>
                <small v-if="find(t) && find(t)?.entrance !== find(t)?.name">{{ find(t)?.entrance }}</small>
                <small v-else-if="!find(t)">执行时按关卡名称查找</small>
              </div>
              <button type="button" class="mobile-edit" :aria-expanded="expanded === i" @click="expanded = expanded === i ? -1 : i">
                {{ t.runs }} 份 · {{ expanded === i ? '收起' : '编辑' }}
              </button>
            </div>
            <div v-if="find(t)?.materials?.length" class="material-pills">
              <span v-for="item in find(t)?.materials" :key="item.id" class="material-pill" :class="{ common: item.common }">
                <img :src="icon(item.icon)" :alt="item.name" @error="fallbackStaminaIcon" />
                {{ item.name }}
              </span>
            </div>
            <div class="selected-footer">
              <label class="runs-field"><span>领奖份数</span><NInputNumber v-model:value="t.runs" size="small" :min="1" :max="50" :precision="0" :input-props="{ 'aria-label':(find(t)?.name || t.target_name) + '领奖份数' }" /></label>
              <div class="actions">
                <NButton size="tiny" quaternary :disabled="!i" @click="move(i, -1)">上移</NButton>
                <NButton size="tiny" quaternary :disabled="i + 1 === list.length" @click="move(i, 1)">下移</NButton>
                <NButton size="tiny" quaternary type="error" @click="remove(i)">移除</NButton>
              </div>
            </div>
          </article>
        </div>
      </div>

      <StaminaPicker v-model:group="group" :account-id="catalog?.accountId" :entries="entries"
                     :selected="list" :legacy="weekly.targets || []" @add="add"/>
    </section>

    <NCheckbox v-if="model.auto_weekly_first || cultivation || !list.length || list.some(t=>find(t)?.supports_double)" v-model:checked="model.prefer_double_claim">
      普通本优先双倍领奖（一次领两份，消耗两份体力）
    </NCheckbox>
    <details v-if="showWeekly" class="sub-details" :open="!!(weeklyFocus || model.auto_weekly_first || weekly.targets?.length || list.some(t=>t.category==='weekly'))">
      <summary>异象巡礼 · 每周最多 {{ weekly.weekly_limit ?? 3 }} 份，每次最多 {{ weekly.max_rewards ?? 3 }} 份</summary>
      <small>仅在清体力已安排的游戏日内生效。本周已确认领取 {{ forecast?.confirmed_weekly ?? '—' }} 份，游戏剩余 {{ forecast?.resources?.weekly_remaining?.value ?? '待读取' }}。</small>
      <div class="weekly-days">
        <NCheckbox v-for="(day, i) in days" :key="day" :checked="(weekly.weekdays || [1, 2, 3, 4, 5, 6, 7]).includes(i + 1)" @update:checked="weekday(i + 1)">周{{ day }}</NCheckbox>
      </div>
      <div class="field-grid">
        <label>每周上限<NInputNumber :value="weekly.weekly_limit ?? 3" :min="0" :max="3" @update:value="v => setWeekly({ weekly_limit: v ?? 3 })" /></label>
        <label>每次上限<NInputNumber :value="weekly.max_rewards ?? 3" :min="1" :max="3" @update:value="v => setWeekly({ max_rewards: v ?? 3 })" /></label>
      </div>
      <label v-if="weekly.targets?.length">
        已保存的优先巡礼
        <NSelect multiple :value="weekly.targets" :options="weekly.targets.map((s: string) => ({ label: s, value: s }))" @update:value="v => setWeekly({ targets: v })" />
      </label>
    </details>

    <section class="forecast" aria-live="polite">
      <div class="forecast-title">
        <h3>执行预览</h3>
        <label v-if="showWeekly">模拟游戏日
          <NSelect :value="previewDay" size="small" :options="days.map((d,i)=>({label:'周'+d,value:i+1}))"
                   :placeholder="forecast ? '今天 · 周'+days[forecast.weekday-1] : '今天'" clearable aria-label="预览游戏日" @update:value="v=>previewDay=v"/>
        </label>
      </div>
      <p v-if="forecast?.weekly_pending" class="pending">执行时先核对本周剩余次数。若仍未读清，将保留体力并结束本次清体力。</p>
      <small v-if="previewDay && showWeekly">使用本周记录试算，切换星期不会修改执行安排。</small>
      <p><b>本次</b>　{{ forecast?.current || previewError || '正在读取计划' }}</p>
      <p><b>接着</b>　{{ forecast?.next || '—' }}</p>
      <small v-if="forecast?.resources?.stamina?.observed_at">试算采用体力读数 {{ forecast.resources.stamina.value ?? '待读取' }} · {{ dateLabel(forecast.resources.stamina.observed_at) }}</small>
      <small v-if="forecast?.resources?.weekly_remaining?.observed_at">巡礼次数 {{ forecast.resources.weekly_remaining.value ?? '本周待读取' }} · {{ dateLabel(forecast.resources.weekly_remaining.observed_at) }}</small>
      <div v-for="(item, i) in forecast?.items" :key="i" class="forecast-item">
        <img class="dungeon-thumb" :src="icon(item.icon)" :alt="item.name" @error="fallbackStaminaIcon" />
        <div class="entry-main">
          <div>
            <b>{{ item.name }}</b> · <span v-if="item.pending">待核对</span><span v-else>预计 {{ item.planned_portions }} / {{ item.portions }} 份</span>
            <span v-if="item.planned_portions"> · {{ item.cost }} 体力</span>
          </div>
          <div v-if="item.materials?.length" class="material-pills">
            <span v-for="material in item.materials" :key="material.id" class="material-pill" :class="{ common: material.common }">
              <img :src="icon(material.icon)" :alt="material.name" @error="fallbackStaminaIcon" />
              {{ material.name }}
            </span>
          </div>
          <small v-if="item.status">{{ item.status }}</small>
        </div>
      </div>
      <p><b>停止条件</b>　{{ forecast?.stop || '—' }}</p>
    </section>

    <details class="sub-details">
      <summary>本次高级参数 · 默认沿用系统或账号设置</summary>
      <div class="advanced-stack">
        <CombatTeamSelect v-model="model.combat_team_slot" />
        <small>队伍编号对应游戏里的编队。需要调整出招时，请在系统设置或账号设置中调整战斗策略。</small>
        <label>{{ model.auto_weekly_first ? '自动清体力额外上限' : '清单额外上限' }}<NInputNumber v-model:value="model.manual_stamina_limit" clearable :min="0" :max="3000" /></label>
        <small v-if="cultivation && !model.auto_weekly_first">仅限制后备清单及其加刷。培养目标和推荐空幕使用本次总预算。</small>
        <NCheckbox v-model:checked="model.clear_remaining">完成份数后使用剩余额度</NCheckbox>
        <label v-if="model.clear_remaining">
          剩余目标
          <NSelect clearable :value="model.remaining_target ? find(model.remaining_target)?.id : null" placeholder="沿用清单末项" :options="remainingOptions" @update:value="setRemaining" />
        </label>
        <label>
          追猎连刷等待上限（秒）<NInputNumber v-model:value="model.hunter_respawn_timeout_seconds" :min="10" :max="120"/>
        </label>
        <label>
          巡礼挑战方式
          <NSelect :value="weekly.mode || 'solo'" :options="[{ label: '单人', value: 'solo' }, { label: '匹配', value: 'matchmaking' }]" @update:value="v => setWeekly({ mode: v })" />
        </label>
        <label v-if="weekly.mode==='matchmaking'">匹配超时（秒）
          <NInputNumber :value="weekly.matchmaking_timeout_seconds" :min="15" :max="600" @update:value="v=>setWeekly({matchmaking_timeout_seconds:v??120})"/>
        </label>
      </div>
    </details>
    <div class="mobile-budget" aria-live="polite">
      <b>{{ summary || '执行时核对体力' }}</b>
      <span>上限 {{ model.stamina_budget }} · 保留 {{ model.stamina_reserve }}</span>
    </div>
  </div>
</template>

<style scoped>
.stamina-settings {
  display: grid;
  gap: 16px;
  container-type: inline-size;
}
.stamina-guides { display: flex; justify-content: flex-end; gap: 14px; flex-wrap: wrap; }
.modes {
  display: flex;
  gap: 4px;
  background: var(--surface-muted);
  padding: 4px;
  border-radius: 8px;
  border: 1px solid var(--border);
}
.modes button {
  flex: 1;
  padding: 9px 10px;
  border: 1px solid transparent;
  background: transparent;
  color: inherit;
  border-radius: 6px;
  cursor: pointer;
}
.modes button[aria-pressed='true'] {
  background: var(--surface);
  border-color: var(--border);
  color: var(--accent);
  font-weight: 700;
}
.cultivation-box {
  display: grid;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-muted);
}
.cultivation-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.gap-list {
  display: grid;
  gap: 8px;
}
.gap-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
}
.gap-info {
  flex: 1;
  min-width: 0;
}
.gap-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.gap-ratio {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.after-select {
  display: grid;
  gap: 6px;
  font-size: 13px;
}
.columns {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.col-box {
  min-width: 0;
  display: grid;
  gap: 8px;
  align-content: start;
}
.stamina-settings h3 {
  margin: 0;
  font-size: 14px;
}
.stamina-settings label,
.stamina-settings small {
  display: block;
}
.stamina-settings small {
  color: var(--muted);
  line-height: 1.5;
  font-size: 12px;
}
.empty-note {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}
.row,
.actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.dungeon-thumb,
.item-thumb {
  width: 34px;
  height: 34px;
  border-radius: 7px;
  object-fit: contain;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  padding: 2px;
  flex: none;
}
.entry-main {
  flex: 1;
  min-width: 0;
}
.entry-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.cost-badge,
.double-badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-secondary);
}
.double-badge {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  color: var(--accent);
}
.material-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.material-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px 2px 4px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-muted);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.3;
}
.material-pill.common {
  opacity: 0.78;
  border-style: dashed;
}
.material-pill img {
  width: 18px;
  height: 18px;
  object-fit: contain;
  border-radius: 4px;
  flex: none;
}
.selected-scroll {
  max-height: 500px;
  overflow-y: auto;
  display: grid;
  gap: 10px;
  padding-right: 4px;
}
.selected-card {
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
}
.selected-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
}
.runs-field {
  display: inline-flex !important;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-secondary);
}
.runs-field :deep(.n-input-number) {
  width: 104px;
}
.budget,.mode-info,.forecast-title,.forecast-title label { display:flex; align-items:center; gap:12px; justify-content:space-between; flex-wrap:wrap; }
.budget { position:sticky; top:0; z-index:3; background:var(--surface); padding:8px 0; border-bottom:1px solid var(--border); }
.budget .field-grid { flex:1; min-width:min(100%,280px); max-width:440px; }
.budget-result strong { display:block; color:var(--text-secondary); font-size:13px; text-wrap:balance; }
.budget-result small { text-wrap:balance; }
.mode-info p { margin:0; font-size:13px; color:var(--text-secondary); }
.forecast-title label { flex-wrap:nowrap; font-size:13px; }
.forecast-title .n-select { width:134px; }
.pending { color:var(--warning-text); }
.field-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.field-grid label {
  font-size: 12px;
  color: var(--text-secondary);
}
.field-grid :deep(.n-input-number) {
  margin-top: 6px;
}
.forecast {
  background: var(--surface-muted);
  border: 1px solid var(--border);
  padding: 14px;
  border-radius: 10px;
  display: grid;
  gap: 6px;
}
.forecast p {
  margin: 0;
  font-size: 13px;
}
.forecast-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
}
.sub-details {
  border-top: 1px solid var(--border);
  padding-top: 8px;
}
summary {
  cursor: pointer;
  padding: 6px 0;
  font-weight: 600;
  font-size: 13px;
}
.weekly-days {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin: 8px 0 12px;
}
.advanced-stack {
  display: grid;
  gap: 12px;
  margin-top: 8px;
}
.mobile-edit,.mobile-budget { display:none; }
@container (max-width: 600px) {
  .mobile-budget {
    display:flex; justify-content:space-between; flex-wrap:wrap; gap:4px;
    color:var(--text-secondary); background:var(--surface); border-top:1px solid var(--border);
    font-size:12px; position:sticky; bottom:0; padding:11px 0; z-index:4;
  }
  .mobile-budget b { color:var(--accent); }
  .mobile-edit {
    display:block; background:var(--accent-soft); color:var(--accent); font-size:12px;
    padding:9px 6px; border:0; border-radius:7px;
  }
  .folded .material-pills,.folded .selected-footer,.folded .entry-main small { display:none; }
  .selected-card { padding:9px; }
  .selected-footer,.actions { gap:4px; }
  .budget { position:static; gap:8px; }
  .budget-result { width:100%; }
  .modes button { padding:7px 2px; font-size:12px; }
  .selected-scroll { max-height:285px; }
  .columns {
    grid-template-columns:minmax(0,1fr);
  }
}
</style>
