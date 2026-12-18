<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NInput, NSelect } from 'naive-ui'
import { Star } from 'lucide-vue-next'
import type { FarmTarget } from '../../api'
import { fallbackStaminaIcon, staminaIconUrl } from '../../staminaIcons'
import { manualTarget, matchesTarget, purposes, searchTargets, type Entry } from './targets'

const props = defineProps<{
  entries: Entry[]; selected: FarmTarget[]; legacy: string[]; accountId?: string
}>()
const emit = defineEmits<{ add: [entry: Entry] }>()
const group = defineModel<string>('group', { required: true })
const search = ref('')
const manualName=ref('')
const category=ref<Entry['category']>('weekly')
const categories=Object.entries(purposes).map(([value,label])=>({value,label}))
const candidate=computed(()=>{
  const name=manualName.value.trim()
  return props.entries.find(e=>e.category===category.value && (e.name===name||e.aliases.includes(name))) || manualTarget(category.value,name)
})
const cacheKey = (name: string) => 'cloud-nte:stamina:' + (props.accountId || 'local') + ':' + name
function read(name: string) {
  try {
    const value = JSON.parse(localStorage.getItem(cacheKey(name)) || '[]')
    if (Array.isArray(value)) return value.filter((id): id is string => typeof id === 'string')
  } catch { /* Browser storage may be disabled. */ }
  return [] as string[]
}
function remember(name: string, ids: string[]) {
  try { localStorage.setItem(cacheKey(name), JSON.stringify(ids)) } catch { /* Keep this session's choices. */ }
  return ids
}
const saved = ref(read('saved')), recent = ref(read('recent'))
const options = [
  { label: '全部用途', value: 'all' }, { label: '收藏', value: 'saved' }, { label: '最近添加', value: 'recent' },
  ...Object.entries(purposes).map(([value,label]) => ({ value,label })),
]
const results = computed(() => searchTargets(props.entries, search.value, group.value,
  group.value === 'recent' ? recent.value : saved.value))
const selected = (e: Entry) => props.selected.find(t => matchesTarget(e,t))
const legacy = (e: Entry) => e.category === 'weekly' && props.legacy.some(name => name === e.name || e.aliases.includes(name))
function toggle(id: string) {
  saved.value = remember('saved', saved.value.includes(id) ? saved.value.filter(x => x !== id) : [...saved.value, id])
}
function add(e: Entry) {
  recent.value = remember('recent', [e.id, ...recent.value.filter(id => id !== e.id)].slice(0, 8))
  emit('add',e)
}
</script>

<template>
  <section class="target-picker">
    <div class="picker-title"><strong>按材料或关卡添加</strong><small>{{ results.length }} 个关卡</small></div>
    <NInput v-model:value="search" clearable placeholder="搜甲硬币、橄榄枝或关卡名"
            :input-props="{ 'aria-label': '搜索副本名称、材料或入口' }"/>
    <div class="filters">
      <NSelect :value="search.trim() ? 'all' : group" :options="options" size="small" aria-label="按材料用途筛选"
               @update:value="v=>{search='';group=v}"/>
      <NButton size="small" secondary :type="!search && group==='weekly'?'primary':'default'" @click="search='';group='weekly'">周本</NButton>
      <NButton size="small" secondary :type="!search && group==='saved'?'primary':'default'" @click="search='';group='saved'">收藏</NButton>
    </div>
    <details>
      <summary>手动输入新关卡名称</summary>
      <div class="manual">
        <NSelect v-model:value="category" :options="categories" aria-label="新关卡分类"/>
        <NInput v-model:value="manualName" maxlength="80" placeholder="输入游戏内完整关卡名"/>
        <small>请核对分类和名称，执行时会在游戏内查找。</small>
        <NButton secondary type="primary" :disabled="!candidate.runnable || legacy(candidate) || (selected(candidate)?.runs??0)>=50 || (!selected(candidate)&&props.selected.length>=20)"
          @click="emit('add',candidate);manualName=''">加入清单</NButton>
      </div>
    </details>
    <div class="choices" :key="group+search">
      <p v-if="!results.length">{{ search ? '没有匹配的材料或关卡' : group==='saved' ? '点击关卡旁的星标即可收藏' : '暂无记录' }}</p>
      <article v-for="e in results" :key="e.id">
        <div class="entry-line">
          <img :src="staminaIconUrl(e.icon)" alt="" @error="fallbackStaminaIcon"/>
          <div class="info">
            <strong>{{ e.name }}</strong>
            <small>{{ purposes[e.category] }} · {{ e.stamina_cost }} 体力/份{{ e.supports_double ? ' · 可双倍' : '' }}</small>
          </div>
          <button type="button" class="star" :aria-label="'收藏'+e.name" :aria-pressed="saved.includes(e.id)" @click="toggle(e.id)">
            <Star :size="16" :fill="saved.includes(e.id)?'currentColor':'none'"/>
          </button>
          <NButton size="small" secondary type="primary" :aria-label="'添加'+e.name"
                   :disabled="!e.runnable || legacy(e) || (selected(e)?.runs ?? 0)>=50 || (!selected(e) && props.selected.length>=20)" @click="add(e)">
            {{ legacy(e) ? '已优先' : selected(e) ? '＋1 份' : e.category==='weekly' ? '优先添加' : '＋ 添加' }}
          </NButton>
        </div>
        <div class="drops">
          <span v-for="m in e.materials.filter(m=>!m.common || (search.trim() && m.name.includes(search.trim())))" :key="m.id">
            <img :src="staminaIconUrl(m.icon)" alt="" @error="fallbackStaminaIcon"/>{{ m.name }}
          </span>
        </div>
        <small v-if="e.entrance && e.entrance !== e.name" class="entrance">入口 · {{ e.entrance }}</small>
        <small v-if="e.status_note || !e.runnable" class="notice">{{ e.status_note || '暂不可用' }}</small>
      </article>
    </div>
  </section>
</template>

<style scoped>
summary{cursor:pointer;color:var(--accent)}.manual{display:grid;gap:8px;padding:10px 0}
.target-picker { display:grid; min-width:0; gap:9px; align-content:start; }
.picker-title,.entry-line,.filters,.drops,.drops span { display:flex; align-items:center; gap:7px; }
.picker-title { justify-content:space-between; }
.filters .n-select,.info { flex:1; min-width:0; }
.choices { max-height:clamp(300px,45vh,520px); overflow:auto; scrollbar-gutter:stable; background:var(--surface); border:1px solid var(--border); padding:0 10px; border-radius:10px; }
article { padding:14px 2px; font-size:13px; overflow-wrap:anywhere; }
article + article { border-top:1px solid var(--border); }
.entry-line > img { width:34px; height:34px; object-fit:contain; }
small,p { color:var(--muted); font-size:12px; display:block; line-height:1.55; }
.star { background:none; border:none; cursor:pointer; padding:0; color:var(--muted); min-width:28px; min-height:34px; display:grid; place-items:center; }
.star[aria-pressed=true] { color:var(--accent); }
.info strong { display:block; line-height:1.45; margin-bottom:2px; }
.entry-line { align-items:center; }
.star:hover,.star:focus-visible { background:var(--accent-soft); border-radius:7px; color:var(--accent); }
.entrance,.notice { margin-top:5px; margin-left:41px; }
.notice { color:var(--text); font-weight:500; }
.drops:empty { display:none; }
.drops { margin:7px 0 0 41px; flex-wrap:wrap; gap:4px; }
.drops span { background:var(--surface-muted); padding:2px 7px 2px 4px; border-radius:6px; gap:4px; font-size:12px; color:var(--text-secondary); }
.drops img { width:18px; height:18px; object-fit:contain; }
@container (max-width:600px) {
  .choices { max-height:248px; }
  .entry-line > img { width:25px; height:25px; }
  .entry-line { gap:4px; }
  .drops,.notice,.entrance { margin-left:29px; }
}
</style>
