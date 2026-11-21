<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NInputNumber, NSelect, NTag } from 'naive-ui'
import type { FarmTarget } from './api'

export type TargetMeta = {
  support_state: 'verified' | 'unverified' | 'unsupported'
  stamina_cost: number
  supports_double: boolean
  drops: string
  status_note: string
}

const props = defineProps<{
  modelValue: FarmTarget[]
  categories: Record<string, string>
  names: Record<string, string[]>
  targetInfo?: Record<string, Record<string, TargetMeta>>
  automatic?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: FarmTarget[]): void }>()
const options = computed(() => Object.entries(props.categories).map(([value, label]) => ({ value, label })))

function patch(index: number, value: Partial<FarmTarget>) {
  emit('update:modelValue', props.modelValue.map((item, i) => (i === index ? { ...item, ...value } : item)))
}
function add() {
  emit('update:modelValue', [...props.modelValue, { category: 'coins', target_name: '硬币记', stage: 1, runs: 1 }])
}
function remove(index: number) {
  emit('update:modelValue', props.modelValue.filter((_, i) => i !== index))
}
function move(index: number, offset: number) {
  const targets = [...props.modelValue]
  ;[targets[index], targets[index + offset]] = [targets[index + offset]!, targets[index]!]
  emit('update:modelValue', targets)
}
function metaFor(category: string, name?: string | null): TargetMeta | null {
  if (!name || !props.targetInfo) return null
  const canonical = category === 'console' && name === '兔子洞·钟表把戏' ? '钟表把戏' : name
  return props.targetInfo[category]?.[canonical] ?? null
}
function stateLabel(state?: TargetMeta['support_state']) {
  if (state === 'verified') return '已验证'
  if (state === 'unverified') return '待实测'
  return '暂未适配'
}
function names(target: FarmTarget) {
  const known = props.names[target.category] || []
  const list = [...new Set([...known, ...(target.target_name ? [target.target_name] : [])])]
  return list.map(value => {
    const meta = metaFor(target.category, value)
    const disabled = !!meta && meta.support_state !== 'verified'
    const suffix = meta
      ? meta.support_state === 'verified'
        ? ` · ${meta.stamina_cost}体力${meta.supports_double ? '/可双倍' : ''}`
        : ` · ${stateLabel(meta.support_state)}`
      : ''
    return { value, label: `${value}${suffix}`, disabled }
  })
}
function category(index: number, value: FarmTarget['category']) {
  const known = props.names[value] || []
  const firstVerified = known.find(n => {
    const m = metaFor(value, n)
    return !m || m.support_state === 'verified'
  })
  patch(index, { category: value, target_name: firstVerified || '', stage: 1 })
}
</script>
<template>
  <div class="target-list">
    <div v-for="(target,index) in modelValue" :key="index" class="target-row" :class="{automatic}">
      <label>副本类型<NSelect :value="target.category" :options="options" @update:value="category(index,$event)"/></label>
      <label>副本 / Boss 名称<NSelect :value="target.target_name||null" filterable :options="names(target)" placeholder="选择已验证的副本或 Boss" @update:value="value=>patch(index,{target_name:value})"/></label>
      <label v-if="!automatic">领奖份数<NInputNumber :value="target.runs" :min="1" :max="50" @update:value="value=>patch(index,{runs:value??1})"/></label>
      <div class="target-actions">
        <NButton size="small" quaternary :disabled="index===0" :aria-label="`上移第 ${index+1} 个目标`" @click="move(index,-1)">↑</NButton>
        <NButton size="small" quaternary :disabled="index===modelValue.length-1" :aria-label="`下移第 ${index+1} 个目标`" @click="move(index,1)">↓</NButton>
        <NButton quaternary type="error" @click="remove(index)">移除</NButton>
      </div>
      <div v-if="metaFor(target.category, target.target_name)" class="target-meta">
        <NTag size="tiny" :type="metaFor(target.category, target.target_name)?.support_state==='verified'?'success':'warning'" :bordered="false">
          {{ stateLabel(metaFor(target.category, target.target_name)?.support_state) }}
        </NTag>
        <span>消耗 {{ metaFor(target.category, target.target_name)?.stamina_cost }} 体力{{ metaFor(target.category, target.target_name)?.supports_double ? '（支持双倍 80）' : '（单倍）' }}</span>
        <span>· 产出：{{ metaFor(target.category, target.target_name)?.drops }}</span>
        <small>{{ metaFor(target.category, target.target_name)?.status_note }}</small>
      </div>
      <p v-else-if="target.target_name" class="target-note">已保留历史目标「{{target.target_name}}」以兼容既有配置；建议优先选择标注为“已验证”的目标。</p>
      <details v-if="!target.target_name" class="legacy-target"><summary>尚未选择名称 · 兼容旧列表位置 {{target.stage}}</summary><p>请优先选择完整名称；未修改的旧配置继续保留原位置，不自动猜测对应 Boss。</p><NInputNumber :value="target.stage" :min="1" :max="30" @update:value="value=>patch(index,{stage:value??1})"/></details>
    </div>
    <p v-if="!modelValue.length" class="helper">暂无目标。当前已实测可用：硬币记、小心鸽子、钟表把戏、音霸魔王。</p>
    <NButton size="small" dashed :disabled="modelValue.length>=20" @click="add">＋ 添加副本目标</NButton>
  </div>
</template>
<style scoped>
.target-list{container-type:inline-size}.target-row{display:grid;grid-template-columns:1.15fr 2.1fr 100px auto;align-items:end;gap:10px;margin-bottom:14px;padding:12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-muted)}.target-row.automatic{grid-template-columns:1.15fr 2.1fr auto}.target-actions{display:flex;gap:3px}.target-row label{display:grid;gap:5px;font-size:12px;color:var(--muted);min-width:0}
.target-meta{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:12px;color:var(--text-secondary);padding-top:6px;border-top:1px dashed var(--border)}
.target-meta small{flex-basis:100%;font-size:11px;color:var(--muted);line-height:1.5}
.target-note,.legacy-target{grid-column:1/-1;margin:0;font-size:12px;color:var(--warning-text);line-height:1.7}.legacy-target summary{cursor:pointer}.legacy-target .n-input-number{max-width:140px}
@container(max-width:700px){.target-row,.target-row.automatic{grid-template-columns:1fr 1fr}.target-actions{justify-self:start}}
@container(max-width:475px){.target-row,.target-row.automatic{grid-template-columns:1fr}}
</style>
