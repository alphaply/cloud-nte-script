<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NCheckbox, NInput, NInputNumber, NModal } from 'naive-ui'
import CombatProfiles from './CombatProfiles.vue'
import { cloneData } from './plans'
import type { WeekSlot } from './weekPlan'
const props=defineProps<{slot:WeekSlot;title:string;targets:any;zone:string}>()
const emit=defineEmits<{close:[];apply:[slot:WeekSlot]}>()
const form=ref(cloneData(props.slot))
</script>
<template>
  <NModal :show="true" preset="card" :title="title" class="week-modal" @update:show="v=>{if(!v)emit('close')}">
    <div class="week-form">
      <label>时段名称<NInput v-model:value="form.name" maxlength="80" placeholder="例如　早间" aria-label="时段名称"/></label>
      <fieldset><legend>运行方式</legend><div class="mode-options">
        <label><input v-model="form.automatic" type="radio" :value="false"/>手动执行</label>
        <label><input v-model="form.automatic" type="radio" :value="true"/>定时执行</label>
      </div></fieldset>
      <label v-if="form.automatic">运行时间 · {{zone}}<input v-model="form.time" type="time" aria-label="运行时间"/></label>
      <details><summary>时限与战斗设置</summary><div class="week-form">
        <label>时段运行上限（分钟）<NInputNumber :value="form.timeout_seconds/60" :min="1" :max="420" @update:value="v=>form.timeout_seconds=(v||65)*60"/></label>
        <NCheckbox v-model:checked="form.defaults.continue_on_step_failure">单个模块失败后继续</NCheckbox>
        <label>游戏日刷新小时<NInputNumber v-model:value="form.defaults.refresh_hour" :min="0" :max="23"/></label>
        <label>单场战斗上限（秒）<NInputNumber v-model:value="form.defaults.combat.timeout_seconds" :min="30" :max="1800"/></label>
        <NCheckbox v-model:checked="form.defaults.combat.auto_dodge">自动闪避</NCheckbox>
        <details><summary>角色战斗档案</summary><CombatProfiles v-model="form.defaults.combat.character_profiles" :builtin="targets.combat_profiles" :defaults="targets.default_combat_profile"/></details>
      </div></details>
    </div>
    <template #footer><div class="week-modal-actions"><NButton @click="emit('close')">取消</NButton>
      <NButton type="primary" :disabled="!form.name.trim() || (form.automatic && !form.time)" @click="emit('apply',form)">应用时段</NButton></div></template>
  </NModal>
</template>
