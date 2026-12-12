<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NButton, NCheckbox, NSelect } from 'naive-ui'
import { api } from './api'
import GuideLink from './GuideLink.vue'
import { characterGuide, guides } from './guides'
import {
  differences, fetchTeams, localTeams, planProfiles, roleNames, teamPack,
  type Pack, type Team,
} from './profileStrategies'

const props = defineProps<{ current: Pack; builtin: Pack; imported?: Pack; filename?: string; scope: string }>()
const emit = defineEmits<{ close: []; backup: []; apply: [pack: Pack] }>()
const teams = ref<Team[]>([]), teamId = ref(''), selected = ref<string[]>([])
const restore = ref(false), loading = ref(false), applying = ref(false)
const source = ref('随助手提供'), loadError = ref(''), error = ref('')
const team = computed(() => teams.value.find(t => t.id === teamId.value))
const incoming = computed(() => props.imported || (team.value ? teamPack(team.value, props.builtin) : undefined))
const review = computed(() => incoming.value && planProfiles(props.current, incoming.value, selected.value, restore.value))
const options = computed(() => teams.value.map(t => ({label:t.name, value:t.id})))
const adjusted = computed(() => team.value ? Object.keys(team.value.changes) : [])
const showOthers = ref(false)
const referenceRows = computed(() => adjusted.value.length ? review.value?.rows.filter(r => !adjusted.value.includes(r.profile.character)) || [] : [])
const visibleRows = computed(() => {
  if (!adjusted.value.length) return review.value?.rows || []
  const main = review.value?.rows.filter(r => adjusted.value.includes(r.profile.character)) || []
  return showOthers.value ? [...main, ...referenceRows.value] : main
})
const keptCustom = computed(() => referenceRows.value.filter(r => r.action === '替换' && !r.include).map(r => r.profile.character))
const blocked = computed(() => review.value?.rows.filter(r => !r.include && r.action !== '已相同' && adjusted.value.includes(r.profile.character)) || [])
const busy = computed(() => loading.value || applying.value)
let request: AbortController | undefined
let closed = false

function choose(name: string, yes: boolean) {
  selected.value = yes ? [...selected.value, name] : selected.value.filter(n => n !== name)
  error.value = ''
}
function selectTeams(items: Team[]) {
  teams.value = items
  if (!items.some(t => t.id === teamId.value)) teamId.value = items[0].id
}
if (!props.imported) {
  try { selectTeams(localTeams(props.builtin)) }
  catch (e) { loadError.value = (e as Error).message }
}
watch([incoming, restore], () => {
  showOthers.value = false
  // Leave all existing customizations unticked, even if a preset changes that role.
  selected.value = (incoming.value?.profiles || []).filter(p =>
    !props.current.profiles.some(old => old.character === p.character) &&
    (props.imported || adjusted.value.includes(p.character))
  ).map(p => p.character)
  error.value = ''
}, {immediate:true})

async function updateTeams() {
  if (busy.value) return
  loading.value = true
  loadError.value = ''
  const controller = new AbortController()
  request = controller
  const timeout = setTimeout(() => controller.abort(), 8000)
  try {
    const list = await fetchTeams(props.builtin, controller.signal)
    if (closed) return
    selectTeams(list)
    source.value = '文档站 · 本次读取'
  } catch (e) {
    loadError.value = e instanceof Error && e.name === 'Error' ? e.message : '未能读取文档站，仍可使用已有方案。'
  } finally {
    clearTimeout(timeout)
    loading.value = false
  }
}
async function apply() {
  const draft = review.value
  if (busy.value || !draft?.dirty || draft.error) return
  applying.value = true
  const origin = JSON.stringify(props.current)
  try {
    const checked = await api<Pack>('/routine/combat-profiles/validate', 'POST', draft.pack)
    if (closed) return
    if (JSON.stringify(props.current) !== origin || review.value !== draft) {
      error.value = '原档案已变化，请重新核对差异。'
      return
    }
    emit('apply', checked)
  } catch (e) { error.value = (e as Error).message }
  finally { applying.value = false }
}
onBeforeUnmount(() => { closed = true; request?.abort() })
</script>

<template>
  <section class="strategy-review" aria-label="策略预览">
    <div class="review-head">
      <strong>{{ imported ? '导入预览' : '配队方案' }}</strong>
      <NButton size="small" quaternary @click="emit('close')">取消预览</NButton>
    </div>
    <template v-if="imported">
      <p>{{ filename }} · {{ imported.profiles.length }} 位角色 · {{ imported.version }}</p>
      <NCheckbox v-model:checked="restore" :disabled="busy">整份恢复备份，替换全部自定义档案</NCheckbox>
      <p v-if="restore" class="advisory" role="alert">
        将完整采用文件内容，档案版本从 {{ current.version }} 改为 {{ imported.version }}。
        {{ review?.removed.length ? '将移除 ' + review.removed.join('、') + ' 的自定义参数。' : '没有需要移除的角色。' }}
      </p>
    </template>
    <template v-else>
      <div class="source-line">
        <span>{{ source }} · {{ teams.length }} 套</span>
        <NButton size="small" :loading="loading" :disabled="applying" @click="updateTeams">从文档站更新</NButton>
      </div>
      <p v-if="loadError" role="alert">{{ loadError }}</p>
      <NSelect v-if="teams.length" v-model:value="teamId" :disabled="busy" :options="options" aria-label="选择配队方案"/>
      <template v-if="team">
        <p>{{ team.intro }}</p>
        <small>{{ adjusted.length ? '教学示例，未实测伤害。仅预选调整过且尚未自定义的角色。' : '内置参数已自动生效。需要固定参数或恢复某个角色时再勾选。' }}</small>
      </template>
      <GuideLink :href="guides.builder">在文档站生成档案</GuideLink>
    </template>
    <template v-if="review">
      <p v-if="!restore">仅写入勾选的角色。同名角色默认保留原值，勾选后会替换整条档案。</p>
      <article v-for="row in visibleRows" :key="row.profile.character" class="strategy-row">
        <div class="review-head">
          <NCheckbox v-if="!restore && row.action !== '已相同'" :checked="row.include" :disabled="busy"
            @update:checked="yes => choose(row.profile.character,yes)">{{ row.action }}{{ row.profile.character }}</NCheckbox>
          <b v-else>{{ row.profile.character }} · {{ row.action }}</b>
          <GuideLink v-if="characterGuide(row.profile.character)" :href="characterGuide(row.profile.character)!">出招说明</GuideLink>
        </div>
        <small>{{ roleNames[row.profile.role] }} · {{ row.profile.skill_order.join(' → ').toUpperCase() }} · 普通驻场 {{ row.profile.field_seconds }} 秒 · Q 后 {{ row.profile.burst_seconds }} 秒</small>
        <div v-for="d in row.action === '新增' ? differences(builtin.profiles.find(p => p.character === row.profile.character), row.profile) : row.diff"
          :key="d.label" class="change">{{ d.label }}　{{ d.before }} → <b>{{ d.after }}</b></div>
      </article>
      <p v-if="blocked.length" class="advisory" role="status">{{ blocked.map(r => r.profile.character).join('、') }} 未勾选，对应调整不会写入。</p>
      <small v-if="keptCustom.length">{{ keptCustom.join('、') }} 将继续使用自定义参数，可能与示例不同。</small>
      <NButton v-if="referenceRows.length" size="small" quaternary :disabled="busy" :aria-expanded="showOthers"
        @click="showOthers=!showOthers">
        {{ showOthers ? '收起' : '查看' }}其余 {{ referenceRows.length }} 位角色{{ referenceRows.some(r => r.include) ? '（含勾选项）' : '' }}
      </NButton>
      <p role="status">将修改 {{ review.changed }} 位，移除 {{ review.removed.length }} 位。{{ scope }}草稿将有 {{ review.pack.profiles.length }} 位自定义角色。</p>
      <p v-if="review.error || error" role="alert">{{ review.error || error }}</p>
      <div class="review-actions">
        <NButton size="small" @click="emit('backup')">备份原档案</NButton>
        <NButton type="primary" :loading="applying" :disabled="loading || !!review.error || !review.dirty" @click="apply">
          {{ restore ? '确认整份恢复' : '应用到' + scope + '草稿' }}
        </NButton>
      </div>
    </template>
  </section>
</template>

<style scoped>
.strategy-review { display:grid; grid-template-columns:minmax(0,1fr); gap:10px; padding:14px; margin:10px 0 16px; border-radius:12px; background:var(--accent-soft); border:1px solid var(--accent-border); font-size:13px; overflow-wrap:anywhere; }
.review-head,.source-line,.review-actions { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:6px; }
.review-head strong { font-size:15px; }
.review-actions { justify-content:flex-end; gap:10px; }
p { margin:0; line-height:1.65; }
small,.source-line { color:var(--muted); font-size:12px; line-height:1.6; }
.strategy-row { padding:8px 12px; background:var(--surface); border:1px solid var(--border); border-radius:8px; }
.change { font-size:12px; margin-top:4px; }
.change b { color:var(--accent); }
.advisory,[role="alert"] { padding:8px; border-radius:6px; color:var(--warning-text); background:var(--warning-surface); }
</style>
