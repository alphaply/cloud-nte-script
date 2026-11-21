<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NCheckbox, NDropdown, useMessage } from 'naive-ui'
import { cloneData, instanceId, type ModuleCatalog, type ModuleDefinition, type ModuleInstance } from './plans'
import { moduleSummary, type WeekPlan, type WeekSlot } from './weekPlan'
import WeekModules from './WeekModules.vue'

const props = defineProps<{slot:WeekSlot;week:WeekPlan;catalog:ModuleCatalog;targets:any;accountName:string}>()
const emit = defineEmits<{common:[kind:string,params:Record<string,any>]}>()
const message = useMessage()
const editing = ref<ModuleInstance>()
const rows = computed(() => props.catalog.modules.flatMap<{def:ModuleDefinition;module:ModuleInstance|undefined}>(def => {
  const instances = props.slot.modules.filter(m => m.kind === def.kind)
  return instances.length ? instances.map(module => ({def,module})) : [{def,module:undefined}]
}))
const enabled = computed(() => props.slot.modules.filter(m => m.enabled))
function make(def:ModuleDefinition):ModuleInstance {
  return {id:instanceId(),kind:def.kind,enabled:false,params:cloneData(props.week.module_defaults[def.kind] ?? {})}
}
function insert(module:ModuleInstance) {
  const modules = props.slot.modules
  if (modules.length >= 50) {message.warning('每个时段最多 50 项');return false}
  const firstGame = modules.findIndex(m => m.kind !== 'cloud_check')
  if (module.kind === 'cloud_check' && firstGame >= 0) modules.splice(firstGame,0,module)
  else modules.push(module)
  return true
}
function toggle(def:ModuleDefinition, module:ModuleInstance|undefined, checked:boolean) {
  if (module) module.enabled = checked
  else insert({...make(def),enabled:checked})
}
function saveParams(_kind:string, params:Record<string,any>) {
  const module = editing.value
  if (!module) return
  const saved = props.slot.modules.find(m => m.id === module.id)
  if (saved) saved.params = cloneData(params)
  else if (!insert({...module,params:cloneData(params)})) return
  editing.value = undefined
}
function adjacent(module:ModuleInstance, offset:number) {
  const peers = enabled.value.filter(m => (m.kind === 'cloud_check') === (module.kind === 'cloud_check'))
  return module.enabled ? peers[peers.indexOf(module)+offset] : undefined
}
function menu(module:ModuleInstance) {
  return [{key:'up',label:'提前执行',disabled:!adjacent(module,-1)},
    {key:'down',label:'延后执行',disabled:!adjacent(module,1)},
    {key:'duplicate',label:'添加相同模块实例',disabled:props.slot.modules.length>=50},
    {key:'remove',label:'移除此实例'}]
}
function action(key:string,module:ModuleInstance) {
  const modules = props.slot.modules
  const index = modules.indexOf(module)
  if (key==='duplicate') insert({...cloneData(module),id:instanceId()})
  else if (key==='remove') modules.splice(index,1)
  else {
    const neighbor = adjacent(module,key==='up'?-1:1)
    if (neighbor) { const target=modules.indexOf(neighbor);modules[index]=neighbor;modules[target]=module }
  }
}
</script>
<template>
  <div class="slot-module-grid">
    <div v-for="{def,module} in rows" :key="module?.id ?? def.kind" class="module-row" :class="{selected:module?.enabled}">
      <div class="module-name"><NCheckbox :checked="!!module?.enabled" :disabled="def.available===false && !module?.enabled" @update:checked="v=>toggle(def,module,v)">{{def.name}}</NCheckbox>
        <small v-if="module?.enabled">第 {{enabled.indexOf(module)+1}} 项</small></div>
      <div class="module-tools"><NButton v-if="def.fields.length" size="tiny" secondary @click="editing=module ?? make(def)">设置</NButton>
        <NDropdown v-if="module" trigger="click" :options="menu(module)" @select="key=>action(key,module!)"><NButton size="tiny" quaternary :aria-label="def.name+'实例操作'">•••</NButton></NDropdown></div>
      <small v-if="module?.enabled" class="summary">{{moduleSummary(module,def)}}</small>
    </div>
  </div>
  <WeekModules v-if="editing" mode="edit" :module="editing" :slot-name="slot.name" :account-name="accountName" :week="week" :catalog="catalog" :targets="targets"
    @apply="saveParams" @common="(kind,params)=>emit('common',kind,params)" @close="editing=undefined"/>
</template>
<style scoped>
.slot-module-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 265px), 1fr));
  gap: 10px;
  padding: 16px 20px;
}

.module-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-content: start;
  align-items: center;
  gap: 6px;
  padding: 11px 13px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--surface);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.module-row:hover {
  border-color: var(--border-strong);
}

.module-row.selected {
  border-color: var(--accent-border);
  background: var(--accent-soft);
}

.module-name,
.module-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}

.module-name {
  flex-wrap: wrap;
}

.module-name small {
  font-size: 11px;
  font-weight: 600;
  background: var(--surface);
  border: 1px solid var(--accent-border);
  color: var(--accent);
  padding: 1px 7px;
  border-radius: 999px;
  line-height: 1.5;
}

.summary {
  grid-column: 1 / -1;
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.module-tools {
  justify-content: flex-end;
}

@media (max-width: 640px) {
  .slot-module-grid {
    grid-template-columns: minmax(0, 1fr);
    padding: 12px;
  }
}
</style>
