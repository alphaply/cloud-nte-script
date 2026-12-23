<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Check, ChevronDown, LoaderCircle, RefreshCw } from 'lucide-vue-next'
import type { ModelEntry } from './wsClient'

const props = defineProps<{
  models: ModelEntry[]
  loading: boolean
  canRefresh: boolean
}>()
const model = defineModel<string>({ required: true })
defineEmits<{ refresh: [] }>()
const input = ref<HTMLInputElement>()
const menu = ref<HTMLElement>()
const open = ref(false), filter = ref(''), cursor = ref(-1), above = ref(true)
const rows = computed(() => {
  const query = filter.value.trim().toLowerCase()
  return query ? props.models.filter(row => row.id.toLowerCase().includes(query)) : props.models
})
const visible = computed(() => open.value && props.models.length > 0)
function reveal() {
  nextTick(() => menu.value?.children[cursor.value]?.scrollIntoView({ block: 'nearest' }))
}
function show(search = false) {
  if (!input.value) return
  const rect = input.value.getBoundingClientRect()
  const area = input.value.closest('form')?.getBoundingClientRect()
  above.value = rect.top - (area?.top || 0) > (area?.bottom || innerHeight) - rect.bottom
  open.value = true
  filter.value = search ? input.value.value : ''
  cursor.value = search ? -1 : rows.value.findIndex(row => row.id === model.value)
  reveal()
}
function choose(id: string) {
  model.value = id
  open.value = false
  input.value?.focus()
}
function toggle() {
  if (visible.value) open.value = false
  else { input.value?.focus(); show() }
}
function navigate(event: KeyboardEvent) {
  if (event.isComposing || !props.models.length) return
  if (event.key === 'Escape' && visible.value) {
    event.preventDefault()
    event.stopPropagation()
    open.value = false
  } else if (event.key === 'Enter' && visible.value) {
    event.preventDefault()
    const selected = rows.value[cursor.value]
    if (selected) choose(selected.id)
    else if (rows.value.length === 1) choose(rows.value[0]!.id)
    else open.value = false
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    if (!visible.value) show()
    const n = rows.value.length
    if (n) {
      cursor.value = event.key === 'ArrowDown' ? (cursor.value + 1) % n : (cursor.value < 1 ? n : cursor.value) - 1
      reveal()
    }
  }
}
watch(() => props.models, () => {
  cursor.value = -1
  if (document.activeElement === input.value) show()
})
</script>

<template>
  <div class="picker">
    <div class="model-input">
      <input ref="input" id="model-id" role="combobox" v-model.trim="model" required maxlength="128"
        placeholder="搜索或输入模型 ID" autocomplete="off" spellcheck="false" aria-autocomplete="list"
        :aria-expanded="visible" aria-controls="model-options"
        :aria-activedescendant="visible && cursor >= 0 ? 'model-' + cursor : undefined"
        @click="show()" @input="show(true)" @keydown="navigate" @blur="open = false"/>
      <button v-if="models.length" type="button" class="quiet icon" tabindex="-1" aria-label="展开模型列表"
        @mousedown.prevent @click="toggle"><ChevronDown :size="15"/></button>
      <div v-show="visible" class="model-menu" :class="{ above }">
        <ul id="model-options" ref="menu" role="listbox" aria-label="可用模型">
          <li v-for="(row, i) in rows" :id="'model-'+i" :key="row.id" role="option"
            :aria-selected="row.id === model" :class="{ current: i === cursor }"
            @mousemove="cursor = i" @mousedown.prevent @click="choose(row.id)">
            <Check :size="14" :style="{ visibility: row.id === model ? 'visible' : 'hidden' }"/>
            <span class="flex">{{ row.id }}</span>
            <small v-if="row.image && row.tools">视觉 · 工具</small>
            <small v-else-if="row.image === false || row.tools === false" class="warning">{{ row.image === false ? '无图片输入' : '无工具调用' }}</small>
          </li>
        </ul>
        <p v-if="!rows.length">没有匹配项，可以直接使用填写的 ID。</p>
      </div>
    </div>
    <button type="button" class="icon" :disabled="loading || !canRefresh" title="刷新模型列表"
      aria-label="刷新模型列表" @click="$emit('refresh')">
      <LoaderCircle v-if="loading" :size="15" class="spin"/><RefreshCw v-else :size="15"/>
    </button>
  </div>
</template>

<style scoped>
.picker { display: flex; gap: 7px; min-width: 0 }
.model-input { flex: 1; min-width: 0; position: relative; display: flex; align-items: center }
.model-input input { width: 100%; padding-right: 30px }
.model-input button { position: absolute; right: 3px }
.picker > .icon { width: 36px }
.model-menu {
  z-index: 1; position: absolute; inset: calc(100% + 4px) 0 auto; padding: 4px;
  border-radius: 8px; border: 1px solid var(--line); background: var(--raised); box-shadow: 0 8px 28px #0005;
}
.model-menu.above { inset: auto 0 calc(100% + 4px) }
.model-menu ul { margin: 0; padding: 0; max-height: min(205px, 29dvh); overflow: auto; overscroll-behavior: contain }
.model-menu li { display: flex; align-items: center; gap: 7px; border-radius: 4px; padding: 8px; font-size: 13px; cursor: pointer; overflow-wrap: anywhere }
.model-menu li.current { background: var(--hover) }
.model-menu [aria-selected=true] { color: var(--accent) }
.model-menu small { font-size: 11px; flex-shrink: 0 }
.model-menu p { padding: 8px }
</style>
