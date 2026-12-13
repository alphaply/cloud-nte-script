<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NEmpty, NSelect, NTag } from 'naive-ui'
import DailyModuleActivity from './DailyModuleActivity.vue'
import PatrolMaterials from './PatrolMaterials.vue'
import AuctionAnalysis from './AuctionAnalysis.vue'
import { api, type Account, type AccountActivity, type RunSummary } from './api'
import { buildMaterialIndex, fallbackStaminaIcon, lookupItemIcon, staminaIconUrl, type CatalogEntry } from './staminaIcons'

const props = defineProps<{
  accounts: Account[]
  runs: RunSummary[]
  catalog?: { target_info?: Record<string, Record<string, CatalogEntry>> } | null
}>()
const emit = defineEmits<{ run: [accountId: string, taskId: string]; open: [runId: string] }>()

type Incentive = { value: number; capacity: number; observed_at: number; source: string; run_id: string }
type Statistics = Omit<AccountActivity, 'resources' | 'weeks'> & {
  weeks: (AccountActivity['weeks'][number] & {
    tycoon_incentive?: Incentive | null
    combat_count: number
    combat_successes: number
    average_combat_seconds: number | null
  })[]
  cultivation: { observed_at: number; materials: { name: string; owned: number; needed: number }[] } | null
}

const selectedAccount = ref<string | null>(null)
const selectedWeek = ref<string | null>(null)
const detailTab = ref<'patrol' | 'daily' | 'breakdown' | 'cultivation' | 'auction'>('patrol')
const activityRevision = ref(0)
const sources: Record<string, string> = {
  volleyball_hub: '排球入口',
  volleyball_placement: '排球周赛结算',
  heist_settlement: '粉爪撤离结算',
}

const report = ref<Statistics | null>(null)
const loading = ref(false)
const error = ref('')
let request = 0

const accountOptions = computed(() => props.accounts.map(account => ({ label: account.name, value: account.id })))
const weekOptions = computed(
  () =>
    report.value?.weeks.map((week, index) => ({
      label: `${index === 0 ? '本周 · ' : ''}${week.week_start} 起`,
      value: week.week_start,
    })) || [],
)
const week = computed(() => report.value?.weeks.find(item => item.week_start === selectedWeek.value))
const incentive = computed(() => week.value?.tycoon_incentive)
const incentivePercent = computed(() => {
  if (!incentive.value || !incentive.value.capacity) return 0
  return Math.min(100, Math.round((incentive.value.value / incentive.value.capacity) * 100))
})
const combatWinRate = computed(() => {
  if (!week.value || !week.value.combat_count) return null
  return Math.round((week.value.combat_successes / week.value.combat_count) * 100)
})
const materialIndex = computed(() => buildMaterialIndex(props.catalog?.target_info))
const cultivation = computed(() => {
  const current = report.value?.cultivation
  if (!current || !week.value || current.observed_at < week.value.starts_at || current.observed_at >= week.value.ends_at) return null
  return current
})
const cultivationGaps = computed(() => cultivation.value?.materials.filter(m => m.owned < m.needed).length ?? 0)

const totals = [
  { key: 'stamina_spent', label: '体力消耗', unit: '点' },
  { key: 'stamina_claims', label: '副本领奖', unit: '次' },
  { key: 'weekly_claims', label: '周本领奖', unit: '次' },
  { key: 'vitality_spent', label: '都市活力', unit: '点' },
  { key: 'city_rounds', label: '店长结算', unit: '轮' },
  { key: 'gifts_sent', label: '羁遇赠礼', unit: '份' },
] as const

function dateTime(value: number | null) {
  return value == null
    ? '尚未读取'
    : new Intl.DateTimeFormat('zh-CN', {
        timeZone: report.value?.timezone || 'Asia/Shanghai',
        dateStyle: 'short',
        timeStyle: 'short',
        hour12: false,
      }).format(new Date(value * 1000))
}

async function load() {
  const id = selectedAccount.value
  const version = ++request
  if (!id) {
    report.value = null
    return
  }
  loading.value = true
  try {
    const next = await api<Statistics>(`/accounts/${id}/statistics`)
    if (version !== request) return
    report.value = next
    activityRevision.value++
    error.value = ''
    if (!next.weeks.some(item => item.week_start === selectedWeek.value)) {
      selectedWeek.value = next.weeks[0]?.week_start || null
    }
  } catch (e) {
    if (version === request) error.value = (e as Error).message
  } finally {
    if (version === request) loading.value = false
  }
}

watch(
  () => props.accounts.map(account => account.id).join(','),
  () => {
    if (!props.accounts.some(account => account.id === selectedAccount.value)) {
      selectedAccount.value = props.accounts[0]?.id || null
    }
  },
  { immediate: true },
)
watch(
  selectedAccount,
  () => {
    report.value = null
    selectedWeek.value = null
    void load()
  },
  { immediate: true },
)
watch(
  () => props.runs.map(r => r.id + ':' + r.status).join(','),
  () => void load(),
)
onBeforeUnmount(() => {
  request++
})
</script>

<template>
  <NEmpty v-if="!accounts.length" description="添加账号后可查看资源与每周记录" class="empty-account" />
  <div v-else class="activity-shell">
    <section class="panel activity-bar">
      <label class="bar-field">
        <span>账号</span>
        <NSelect v-model:value="selectedAccount" size="small" :options="accountOptions" />
      </label>
      <label v-if="weekOptions.length" class="bar-field">
        <span>统计周</span>
        <NSelect v-model:value="selectedWeek" size="small" :options="weekOptions" aria-label="统计周" />
      </label>
      <NButton class="refresh-records" size="small" :loading="loading" @click="load">刷新记录</NButton>
      <p v-if="report" class="bar-note">{{ report.timezone }} · 游戏日 {{ String(report.refresh_hour).padStart(2, '0') }}:00 刷新</p>
    </section>

    <NAlert v-if="error" type="error">{{ error }}</NAlert>

    <template v-if="report && week">
      <section class="panel detail-panel">
        <div class="detail-tabs" role="tablist" aria-label="统计明细分类">
          <button type="button" role="tab" :aria-selected="detailTab === 'patrol'" @click="detailTab = 'patrol'">锄大地素材</button>
          <button type="button" role="tab" :aria-selected="detailTab === 'daily'" @click="detailTab = 'daily'">
            每日执行
          </button>
          <button type="button" role="tab" :aria-selected="detailTab === 'auction'" @click="detailTab = 'auction'">即刻落槌分析</button>
          <button type="button" role="tab" :aria-selected="detailTab === 'breakdown'" @click="detailTab = 'breakdown'">
            资源与战斗
          </button>
          <button type="button" role="tab" :aria-selected="detailTab === 'cultivation'" @click="detailTab = 'cultivation'">
            培养材料缺口
            <span v-if="cultivationGaps" class="tab-badge">{{ cultivationGaps }}</span>
          </button>
        </div>

        <PatrolMaterials
          v-if="detailTab === 'patrol'"
          :days="week.days"
          :today="report.game_date"
          :material-index="materialIndex"
        />
        <DailyModuleActivity
          v-else-if="detailTab === 'daily'"
          :days="week.days"
          :today="report.game_date"
        />

        <AuctionAnalysis
          v-else-if="detailTab === 'auction' && selectedAccount"
          :account="selectedAccount"
          :start="week.starts_at"
          :end="week.ends_at"
          :revision="activityRevision"
          :timezone="report.timezone"
        />
        <div v-else-if="detailTab === 'breakdown'" class="breakdown-pane">
          <section class="summary-grid">
            <article class="incentive-card">
              <div class="card-head">
                <h3>大亨计划激励金</h3>
                <NTag v-if="incentive" size="small" :bordered="false" :type="incentive.value >= incentive.capacity ? 'success' : 'info'">
                  {{ incentivePercent }}%
                </NTag>
              </div>
              <template v-if="incentive">
                <div class="amount">
                  <strong>{{ incentive.value.toLocaleString('zh-CN') }}</strong>
                  <span>/ {{ incentive.capacity.toLocaleString('zh-CN') }}</span>
                </div>
                <div class="progress-track" role="progressbar" :aria-valuenow="incentive.value" :aria-valuemax="incentive.capacity" aria-label="大亨计划激励金进度">
                  <div class="progress-fill" :style="{ width: incentivePercent + '%' }" />
                </div>
                <div class="observation">
                  <span>{{ incentive.value >= incentive.capacity ? '本期已达上限' : '距上限还差 ' + (incentive.capacity - incentive.value).toLocaleString('zh-CN') }}</span>
                  <NButton text size="tiny" type="primary" @click="emit('open', incentive.run_id)">
                    {{ sources[incentive.source] ?? '游戏画面' }} · {{ dateTime(incentive.observed_at) }} ↗
                  </NButton>
                </div>
              </template>
              <p v-else class="helper" style="margin-top:10px">所选周暂无激励金读数。</p>
            </article>

            <article class="kpi-group-card">
              <div class="card-head">
                <h3>战斗表现</h3>
                <NTag v-if="combatWinRate != null" size="tiny" :bordered="false" :type="combatWinRate >= 90 ? 'success' : 'warning'">
                  胜率 {{ combatWinRate }}%
                </NTag>
              </div>
              <div class="kpi-row">
                <div><span>战斗场次</span><strong>{{ week.combat_count }}<small>场</small></strong></div>
                <div><span>成功战斗</span><strong>{{ week.combat_successes }}<small>场</small></strong></div>
                <div>
                  <span>平均耗时</span>
                  <strong>{{ week.average_combat_seconds ?? '—' }}<small v-if="week.average_combat_seconds != null">秒</small></strong>
                </div>
              </div>
            </article>
          </section>
          <div class="table-wrap">
            <table class="breakdown-table">
              <thead>
                <tr>
                  <th>游戏日期</th>
                  <th v-for="item in totals" :key="item.key">{{ item.label }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="day in week.days" :key="day.game_date" :class="{ today: day.game_date === report.game_date }">
                  <td>
                    {{ day.game_date }}
                    <NTag v-if="day.game_date === report.game_date" size="tiny" :bordered="false" type="info" style="margin-left:6px">今日</NTag>
                  </td>
                  <td v-for="item in totals" :key="item.key">{{ day[item.key] }}</td>
                </tr>
              </tbody>
              <tfoot>
                <tr>
                  <td>本周合计</td>
                  <td v-for="item in totals" :key="item.key">{{ week.totals[item.key] }}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </div>

        <div v-else-if="detailTab === 'cultivation'" class="cultivation-pane">
          <template v-if="cultivation?.materials.length">
            <div class="cultivation-meta">
              <span>最近采样 {{ dateTime(cultivation.observed_at) }}</span>
              <span>共 {{ cultivation.materials.length }} 项材料 · {{ cultivationGaps }} 项仍有缺口</span>
            </div>
            <div class="cultivation-grid">
              <article v-for="mat in cultivation.materials" :key="mat.name" class="mat-card" :class="{ done: mat.owned >= mat.needed }">
                <img
                  class="mat-icon"
                  :src="staminaIconUrl(lookupItemIcon(mat.name, materialIndex))"
                  :alt="mat.name"
                  @error="fallbackStaminaIcon"
                />
                <div class="mat-main">
                  <div class="mat-top">
                    <b>{{ mat.name }}</b>
                    <NTag size="tiny" :bordered="false" :type="mat.owned >= mat.needed ? 'success' : 'warning'">
                      {{ mat.owned >= mat.needed ? '已补齐' : `缺 ${Math.max(0, mat.needed - mat.owned)}` }}
                    </NTag>
                  </div>
                  <div class="mat-progress">
                    <div
                      class="mat-progress-fill"
                      :style="{ width: Math.min(100, mat.needed ? Math.round((mat.owned / mat.needed) * 100) : 100) + '%' }"
                    />
                  </div>
                  <div class="mat-sub">
                    <span>{{ mat.owned }} / {{ mat.needed }}</span>
                    <span v-if="materialIndex.get(mat.name)?.entry">出处：{{ materialIndex.get(mat.name)?.entry.name }}</span>
                  </div>
                </div>
              </article>
            </div>
          </template>
          <NEmpty v-else description="所选周没有培养材料采样记录" style="padding:36px 0" />
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.empty-account {
  padding: 60px;
}
.activity-shell {
  display: grid;
  gap: 16px;
}
.activity-bar {
  padding: 16px 20px;
  display: flex;
  align-items: flex-end;
  gap: 14px;
  flex-wrap: wrap;
}
.bar-field {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 5px;
  width: 210px;
  font-size: 12px;
  color: var(--muted);
}
.bar-note {
  align-self: center;
  margin: 0 0 0 auto;
  font-size: 12px;
  color: var(--muted);
}
.summary-grid {
  margin-bottom: 18px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.card-head h3 {
  margin: 0;
  font-size: 14px;
  color: var(--text);
}
.incentive-card,
.kpi-group-card {
  display: grid;
  gap: 12px;
  align-content: space-between;
}
.amount {
  display: flex;
  align-items: baseline;
  gap: 6px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.amount strong {
  font-size: 26px;
  color: var(--accent);
}
.progress-track {
  height: 8px;
  border-radius: 999px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
  transition: width 0.25s ease;
}
.observation {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--muted);
}
.kpi-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.kpi-row > div {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
}
.kpi-row span {
  display: block;
  font-size: 12px;
  color: var(--muted);
}
.kpi-row strong {
  display: block;
  margin-top: 4px;
  font-size: 20px;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}
.kpi-row small {
  font-size: 11px;
  font-weight: 400;
  color: var(--muted);
  margin-left: 3px;
}
.detail-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
}
.detail-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border);
}
.detail-tabs button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13.5px;
  font-weight: 500;
}
.detail-tabs button:hover:not([aria-selected='true']) {
  background: var(--surface-hover);
  color: var(--accent);
}
.detail-tabs button[aria-selected='true'] {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  color: var(--accent);
  font-weight: 600;
}
.tab-badge {
  font-size: 11px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--accent);
  color: #ffffff;
}
.breakdown-table td:not(:first-child),
.breakdown-table th:not(:first-child) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.breakdown-table tr.today td {
  background: var(--accent-soft);
}
.breakdown-table tfoot td {
  font-weight: 700;
  border-top: 2px solid var(--border-strong);
  background: var(--surface-muted);
}
.cultivation-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 12px;
}
.cultivation-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 12px;
}
.mat-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-muted);
}
.mat-card.done {
  opacity: 0.78;
}
.mat-icon {
  width: 38px;
  height: 38px;
  object-fit: contain;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--border);
  padding: 3px;
  flex: none;
}
.mat-main {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 6px;
}
.mat-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mat-top b {
  font-size: 13.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mat-progress {
  height: 5px;
  border-radius: 999px;
  background: var(--surface);
  overflow: hidden;
}
.mat-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
}
.mat-sub {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
@media (max-width: 820px) {
  .summary-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 600px) {
  .activity-bar {
    display: grid;
    grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.1fr);
    align-items: end;
    gap: 8px;
    padding: 12px 16px;
  }
  .bar-field {
    min-width: 0;
    width: auto;
  }
  .refresh-records {
    grid-column: 2;
    grid-row: 2;
    justify-self: end;
  }
  .bar-note {
    grid-column: 1 / -1;
    grid-row: 2;
    justify-self: start;
    max-width: calc(100% - 92px);
    margin: 0;
  }
  .detail-panel {
    min-width: 0;
    gap: 12px;
  }
  .detail-tabs {
    flex-wrap: nowrap;
    gap: 2px;
    padding-bottom: 8px;
    overflow-x: auto;
  }
  .detail-tabs button {
    flex: none;
    padding: 6px;
    font-size: 13px;
  }
  .kpi-row {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
  }
}
</style>
