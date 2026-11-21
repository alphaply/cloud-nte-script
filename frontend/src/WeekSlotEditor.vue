<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NCheckbox, NCheckboxGroup, NInput, NInputNumber } from 'naive-ui'
import CombatProfiles from './CombatProfiles.vue'
import SlotModuleList from './SlotModuleList.vue'
import { cloneData, type ModuleCatalog } from './plans'
import { dayLabels } from './schedule'
import type { WeekSlot, WeekPlan } from './weekPlan'
const props=defineProps<{slot:WeekSlot;week:WeekPlan;creating:boolean;catalog:ModuleCatalog;accountName:string;targets:any}>()
const emit=defineEmits<{close:[];apply:[slot:WeekSlot,days:number[]];common:[kind:string,params:Record<string,any>]}>()
const form=ref(cloneData(props.slot))
const selected=ref<number[]>(props.creating ? [1,2,3,4,5,6,7] : [form.value.weekday])
const conflicts=computed(()=>form.value.automatic && form.value.time ? selected.value.filter(d=>props.week.slots.some(s=>s.id!==form.value.id && s.weekday===d && s.automatic && s.time===form.value.time)) : [])
</script>
<template>
  <article class="week-slot slot-form">
    <div class="slot-fields">
      <label>时段名称<NInput v-model:value="form.name" maxlength="80" aria-label="时段名称"/></label>
      <fieldset><legend>运行方式</legend><div class="mode-options"><label><input v-model="form.automatic" type="radio" :value="false"/>手动</label>
      <label><input v-model="form.automatic" type="radio" :value="true"/>定时</label></div></fieldset>
      <label v-if="form.automatic">运行时间<input v-model="form.time" type="time" required aria-label="运行时间"/></label>
      <div><small>账号时区</small><div>{{week.timezone}}</div></div>
    </div>
    <div v-if="creating" class="slot-days"><div class="mode-options">
      <NButton size="small" @click="selected=[1,2,3,4,5,6,7]">每天</NButton><NButton size="small" @click="selected=[1,2,3,4,5]">工作日</NButton>
      <NButton size="small" @click="selected=[6,7]">周末</NButton></div>
      <NCheckboxGroup v-model:value="selected" class="week-check-days"><NCheckbox v-for="(label,i) in dayLabels" :key="label" :value="i+1">{{label}}</NCheckbox></NCheckboxGroup>
    </div>
    <p v-if="conflicts.length" role="status">{{conflicts.map(d=>dayLabels[d-1]).join('、')}} 已有 {{form.time}} 的时段，添加后将分别触发。</p>
    <SlotModuleList :slot="form" :week="week" :targets="targets" :catalog="catalog" :account-name="accountName" @common="(kind,p)=>emit('common',kind,p)"/>
    <details class="advanced"><summary>高级设置</summary><div class="week-form">
      <label>整个时段最长用时（分钟）<NInputNumber :value="form.timeout_seconds/60" :min="1" :max="420" @update:value="v=>form.timeout_seconds=(v||65)*60"/></label>
      <NCheckbox v-model:checked="form.defaults.continue_on_step_failure">单个模块失败后继续</NCheckbox>
      <label>游戏日刷新小时<NInputNumber v-model:value="form.defaults.refresh_hour" :min="0" :max="23"/></label>
      <label>单场战斗上限（秒）<NInputNumber v-model:value="form.defaults.combat.timeout_seconds" :min="30" :max="1800"/></label>
      <NCheckbox v-model:checked="form.defaults.combat.auto_dodge">自动闪避</NCheckbox>
      <details><summary>角色战斗档案</summary><CombatProfiles v-model="form.defaults.combat.character_profiles" :builtin="targets.combat_profiles" :defaults="targets.default_combat_profile"/></details>
    </div></details>
    <footer class="week-modal-actions"><NButton @click="emit('close')">取消</NButton>
      <NButton type="primary" :disabled="!form.name.trim() || (form.automatic && !form.time) || !selected.length" @click="emit('apply',form,selected)">{{creating?'添加到 '+selected.length+' 天':'应用时段'}}</NButton></footer>
  </article>
</template>
<style scoped>
.slot-fields{display:flex;align-items:center;gap:18px;flex-wrap:wrap;background:#f6f9fc}.slot-fields label,.slot-fields small{display:grid;gap:5px}.slot-fields fieldset{border:0;padding:0}.slot-fields,.slot-days,.advanced,.week-modal-actions,.slot-form>p{padding:14px 18px}.slot-form>p{margin:0;color:#8b5605;background:#fff8ec}.advanced summary{cursor:pointer}.advanced .week-form{max-width:540px}.week-modal-actions{border-top:1px solid #e4e9ef}
</style>
