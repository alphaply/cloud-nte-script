<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NDrawer, NDrawerContent, NInput, NSelect, useMessage } from 'naive-ui'
import { cloneData, type ModuleCatalog, type ModuleDefinition, type ModuleInstance } from './plans'
import { TIMEZONE_OPTIONS } from './theme'
import type { WeekPlan } from './weekPlan'
import ModuleParameters from './ModuleParameters.vue'

const props = defineProps<{
  mode:'add'|'edit'|'account'; accountName:string; week:WeekPlan; catalog:ModuleCatalog
  targets:any; module?:ModuleInstance; slotName?:string; initialKind?:string; immediate?:boolean
}>()
const emit = defineEmits<{
  close:[]; apply:[kind:string, params:Record<string,any>]; common:[kind:string, params:Record<string,any>]
  timezone:[value:string]
}>()
const message = useMessage()
const search = ref(''), zone = ref(props.week.timezone)
const selected = ref<ModuleDefinition>()
const form = ref<Record<string,any>>({})
const common = computed(()=>props.mode==='account')
const title = computed(()=>selected.value?.name || (common.value?'账号常用配置':'添加模块'))
const choices = computed(()=>props.catalog.modules.filter(m=>(!common.value||m.fields.length)
  && (m.name+' '+m.help?.summary).includes(search.value.trim())))

function choose(def:ModuleDefinition) {
  selected.value = def
  form.value = cloneData(props.module?.params ?? props.week.module_defaults[def.kind] ?? {})
  if (props.mode==='add' && !def.fields.length) emit('apply',def.kind,{})
}
const initial = props.catalog.modules.find(m=>m.kind===(props.module?.kind || props.initialKind))
if (initial) choose(initial)
function apply(asDefault=false) {
  if (!selected.value) return
  if (selected.value.kind==='gifts' && form.value.gifts.some((g:{character:string})=>!g.character.trim())) {
    message.warning('请填写赠礼角色名称')
    return
  }
  if (asDefault || common.value) {
    emit('common',selected.value.kind,cloneData(form.value))
    if (common.value) selected.value=undefined
  } else emit('apply',selected.value.kind,cloneData(form.value))
}
function applyZone() {
  try { new Intl.DateTimeFormat('zh-CN',{timeZone:zone.value}).format() }
  catch { message.error('请输入有效时区，例如 Asia/Shanghai'); return }
  emit('timezone',zone.value)
}
</script>

<template>
  <NDrawer :show="true" width="min(600px, 100vw)" @update:show="v=>{if(!v)emit('close')}">
    <NDrawerContent :title="title" closable>
      <div class="module-context">{{accountName}}<span v-if="slotName"> / {{slotName}}</span></div>
      <template v-if="!selected">
        <template v-if="common">
          <div class="zone-field"><label>账号时区</label><div><NSelect v-model:value="zone" filterable tag :options="TIMEZONE_OPTIONS" aria-label="账号时区"/><NButton :disabled="zone===week.timezone" @click="applyZone">应用</NButton></div></div>
          <p class="common-note">添加模块时会复制这里的参数。已安排的时段保留各自的配置。</p>
        </template>
        <NInput v-model:value="search" clearable placeholder="查找模块" aria-label="查找模块"/>
        <div class="module-catalog">
          <button v-for="def in choices" :key="def.kind" type="button" :disabled="immediate && def.available===false" :aria-label="(common?'配置':'选择')+def.name" @click="choose(def)">
            <span class="choice-top"><strong>{{def.name}}</strong><span>{{common?'编辑':def.fields.length?'配置':'添加'}} ›</span></span>
            <span>{{def.help?.summary}}</span><small>{{def.notice || def.requirement}}</small>
          </button>
          <p v-if="!choices.length" class="common-note">没有匹配的模块</p>
        </div>
      </template>
      <template v-else>
        <NButton v-if="mode!=='edit'" text @click="selected=undefined">← {{common?'账号常用配置':'模块库'}}</NButton>
        <div class="module-instructions"><strong>{{selected.help?.summary}}</strong><p>{{selected.requirement}}</p>
          <details v-if="selected.help?.description"><summary>运行说明</summary><p>{{selected.help.description}}</p></details>
        </div>
        <ModuleParameters v-if="selected.fields.length" v-model="form" :kind="selected.kind" :catalog="targets"/>
      </template>
      <template #footer>
        <template v-if="selected">
          <NButton v-if="!immediate && !common && selected.fields.length" text @click="apply(true)">存为此账号常用配置</NButton>
          <NButton type="primary" @click="apply()">{{common?'应用常用配置':mode==='edit'?'应用修改':immediate?'加入本次运行':'加入此时段'}}</NButton>
        </template>
        <NButton v-else @click="emit('close')">完成</NButton>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>
<style scoped>
.module-context,
.common-note,
.module-catalog small {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.65;
}

.module-context {
  margin-bottom: 16px;
}

.common-note {
  margin: 14px 0;
}

.module-catalog {
  display: grid;
  gap: 10px;
  margin-top: 14px;
}

.module-catalog button {
  display: grid;
  gap: 5px;
  text-align: left;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  color: var(--text-secondary);
  padding: 13px 15px;
  font: inherit;
  transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
}

.module-catalog button:hover:not(:disabled),
.module-catalog button:focus-visible:not(:disabled) {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  box-shadow: 0 2px 8px var(--accent-focus-ring);
  outline: none;
}

.module-catalog button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.choice-top,
.zone-field > div {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.choice-top strong,
.module-instructions strong {
  color: var(--text);
}

.choice-top > span {
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

.module-catalog small {
  font-size: 12px;
}

.module-instructions {
  margin: 16px 0 0;
  padding: 14px 16px;
  border-left: 3px solid var(--accent);
  border-radius: 0 8px 8px 0;
  background: var(--accent-soft);
}

.module-instructions p,
.module-instructions summary {
  font-size: 13px;
  line-height: 1.7;
  margin: 6px 0;
  color: var(--text-secondary);
}

.module-instructions summary {
  cursor: pointer;
}

.zone-field {
  margin-bottom: 14px;
}

.zone-field label {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 7px;
}

.zone-field .n-select {
  min-width: 0;
  flex: 1;
}

.module-instructions + :deep(.module-parameters) > .n-checkbox {
  display: flex;
  margin-bottom: 12px;
}
</style>
