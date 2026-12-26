<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NCheckbox, NSelect } from 'naive-ui'
import { ChevronDown, ChevronUp, GripVertical } from 'lucide-vue-next'
import { buffModes, changeBuffMode, changeTeamMode, displaySlots, laneNames, movePriority, namesAsOptions, teamModes,
  type Lane, type LaneConfig, type RealmPreview, type SupplyDefinition } from './settings'

const row = defineModel<LaneConfig>({required:true})
const props = defineProps<{
  lane: Lane; active: boolean; characters: string[]; supplies: SupplyDefinition[]
  custom: boolean; preferences: boolean
  snapshot?: RealmPreview['snapshot']; presetOptions: {label:string;value:number}[]
}>()
const label = computed(() => laneNames[props.lane])
const editing = ref(false)
const dragged = ref<number>()
const info = computed(() => props.snapshot?.info?.[props.lane])
const options = computed(() => namesAsOptions(props.characters))
const mainOptions = computed(() => {
  const team = row.value.team
  const preset = props.snapshot?.presets?.find(p => p.slot === team.preset)
  const members = team.mode==='preset' ? preset?.members : team.mode==='keep' ? info.value?.current
    : team.members.every(Boolean) ? team.members : null
  return members ? namesAsOptions(members.filter((s):s is string => !!s)) : options.value
})
const supplyOptions = computed(() => props.supplies.map(({name,kind,reference_price}) => {
  const item = props.snapshot?.supplies?.find(i => i.name===name)
  const state = !item ? '参考 '+reference_price+' 幽翎羽' : item.used_at ? '已用于'+item.used_at
    : item.locked ? '已锁定' : item.equipped ? laneNames[item.equipped]+'装备中'
    : item.owned ? '已拥有' : item.price ? item.price+' 幽翎羽' : '待核对'
  return {label:[name, kind, state].join(' · '), value:name}
}))
const selected = computed(() => {
  const b = row.value.buff
  return [b.selected, ...b.order, ...b.prefer].flatMap(name => props.supplies.filter(s => s.name===name))
})
function startDrag(event: DragEvent, index: number) {
  dragged.value = index
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', row.value.buff.order[index] ?? '')
  }
}
function drop(index: number) {
  if (dragged.value != null) movePriority(row.value.buff, dragged.value, index)
  dragged.value = undefined
}
</script>

<template>
  <section class="lane-card" :class="{ dormant: !active }" :aria-label="label+'配置'">
    <header>
      <strong>{{ label }}</strong>
      <span v-if="!active">本次预览跳过，配置保留</span>
      <span v-else-if="info?.weaknesses?.length">推荐属性 {{ info.weaknesses.join('、') }}</span>
      <NButton v-if="!active && (custom || preferences)" text size="small" @click="editing=!editing">{{ editing ? '收起' : '编辑备用配置' }}</NButton>
    </header>
    <template v-if="active || editing">
      <p v-if="info?.resonance?.length" class="note">异境共鸣（只读） · {{ info.resonance.join('、') }}</p>
      <p v-if="info?.current" class="note">原队 · {{ displaySlots(info.current.join('、')) }}</p>
      <p v-else-if="info?.occupied_slots?.length" class="note">
        原队第 {{ info.occupied_slots.join('、') }} 号位有角色。{{ custom ? '套队前需核对原队顺序。' : '未识别的角色将使用通用轮转。' }}
      </p>
      <p v-else-if="!custom" class="note">开战时直接沿用游戏内原队，保留空位。</p>
      <p v-if="info?.supply_slot==='occupied' && !preferences" class="note">已装备补给，本次保留。</p>
      <p v-if="info?.boss || info?.enemy_types || info?.record_seconds!=null" class="note">
        <span v-if="info.boss">首领战　</span>
        <span v-if="info.enemy_types">敌人 {{ info.enemy_types }} 种　</span>
        <span v-if="info.record_seconds!=null">已有成绩 {{ info.record_seconds }} 秒</span>
      </p>
      <div class="fields" v-if="custom || preferences">
        <label v-if="custom">队伍方案
          <NSelect :aria-label="label+'队伍方案'" :value="row.team.mode" :options="teamModes"
                   @update:value="mode => changeTeamMode(row.team, mode)"/>
        </label>
        <label v-if="custom && row.team.mode==='auto'">自动配队来源
          <NSelect v-model:value="row.team.pool" :aria-label="label+'配队来源'"
                   :options="[{ label:'从已有预设选',value:'presets' },{label:'从角色池补位',value:'roster'}]"/>
        </label>
        <label v-if="custom && row.team.mode==='preset'">游戏预设
          <NSelect v-model:value="row.team.preset" :aria-label="label+'预设'" :options="presetOptions"/>
        </label>
        <label v-if="preferences">补给偏好
          <NSelect :aria-label="label+'补给偏好'" :value="row.buff.mode" :options="buffModes"
                   @update:value="mode => changeBuffMode(row.buff, mode)"/>
        </label>
      </div>
      <div v-if="custom && ['manual','auto'].includes(row.team.mode)" class="slots">
        <label v-for="(_,index) in row.team.members" :key="index">{{ index+1 }} 号位
          <NSelect v-model:value="row.team.members[index]" :aria-label="label+(index+1)+'号位'"
                   filterable tag clearable :options="options" :placeholder="row.team.mode==='manual'?'选角色':'自动补位'"/>
        </label>
      </div>
      <div class="fields" v-if="custom">
        <label>指定主输出
          <NSelect v-model:value="row.team.preferred_main_dps" clearable filterable tag
                   :aria-label="label+'主输出'" :options="mainOptions" placeholder="按出招档案"/>
        </label>
        <label v-if="row.team.mode==='auto'">优先角色
          <NSelect v-model:value="row.team.prefer" filterable multiple tag :max-tag-count="2"
                   :aria-label="label+'优先角色'" :options="options" placeholder="可多选"/>
        </label>
        <NCheckbox v-model:checked="row.team.require_sustain">必须有生存角色</NCheckbox>
      </div>
      <p v-if="custom && row.team.mode==='keep'" class="note">保留游戏内本行编队，核实全部上阵角色和空槽后开始。</p>
      <template v-if="preferences && row.buff.mode!=='keep'">
        <div class="fields">
          <label v-if="row.buff.mode==='specific'">指定补给
            <NSelect v-model:value="row.buff.selected" filterable :aria-label="label+'指定补给'"
                     :options="supplyOptions" placeholder="请选择补给"/>
          </label>
          <label v-if="row.buff.mode==='priority'">添加优先项
            <NSelect v-model:value="row.buff.order" multiple filterable :aria-label="label+'补给优先级'"
                     :max-tag-count="1" :options="supplyOptions" placeholder="按顺序选择补给"/>
          </label>
          <label v-if="row.buff.mode==='smart'">优先考虑
            <NSelect v-model:value="row.buff.prefer" multiple filterable :aria-label="label+'优先补给'"
                     :max-tag-count="2" :options="supplyOptions" placeholder="结合弱点与减员推荐"/>
          </label>
          <label>没有可用项时
            <NSelect v-model:value="row.buff.on_miss" :options="[
              {label:'保留现状',value:'keep'},{label:'尝试其他可用项',value:'next'},{label:'暂停核对',value:'pause'}]"/>
          </label>
        </div>
        <ol v-if="row.buff.mode==='priority' && row.buff.order.length" class="priority">
          <li v-for="(name,index) in row.buff.order" :key="name" draggable="true"
              @dragstart="startDrag($event,index)" @dragover.prevent @drop.prevent="drop(index)" @dragend="dragged=undefined">
            <GripVertical :size="14" aria-hidden="true"/>
            <span>{{ index+1 }} · {{ name }}</span>
            <NButton text :disabled="index===0" :aria-label="'上移'+name" @click="movePriority(row.buff,index,index-1)">
              <ChevronUp :size="16"/>
            </NButton>
            <NButton text :disabled="index===row.buff.order.length-1" :aria-label="'下移'+name" @click="movePriority(row.buff,index,index+1)">
              <ChevronDown :size="16"/>
            </NButton>
          </li>
        </ol>
        <p class="note" v-for="item in selected" :key="item.name">{{ item.name }} · {{ item.effect }}</p>
        <label>禁用补给
          <NSelect v-model:value="row.buff.exclude" filterable multiple :options="supplyOptions"
                   :aria-label="label+'禁用补给'" placeholder="不排除任何项"/>
        </label>
      </template>
    </template>
  </section>
</template>

<style scoped>
.lane-card{min-width:0;display:grid;gap:12px;border-radius:12px;border:1px solid var(--border);padding:15px;background:var(--surface)}
header{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header strong{font-size:14px;color:var(--accent)}
header span,.note{font-size:12px;color:var(--muted);margin:0}
header .n-button{margin-left:auto}
.dormant{background:var(--surface-soft,var(--surface));border-style:dashed}
.dormant strong{color:var(--muted)}
.fields,.slots{display:grid;gap:10px;align-items:end;grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr))}
.slots{grid-template-columns:repeat(4,minmax(0,1fr))}
.n-checkbox{align-self:center;margin-top:17px}
.priority{display:grid;gap:6px;list-style:none;margin:0;padding:0}
.priority li{display:flex;align-items:center;gap:8px;background:var(--accent-soft);padding:7px 10px;border-radius:7px;cursor:grab;color:var(--text-secondary)}
.priority span{flex:1}
@container realm (max-width:525px){.slots{grid-template-columns:repeat(2,minmax(0,1fr))}.n-checkbox{margin-top:0}}
</style>
