<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NInput, NInputNumber, NSelect } from 'naive-ui'
import type { FarmTarget } from './api'
const props = defineProps<{modelValue: FarmTarget[]; categories: Record<string,string>}>()
const emit = defineEmits<{(e:'update:modelValue', value:FarmTarget[]):void}>()
const options = computed(()=>Object.entries(props.categories).map(([value,label])=>({value,label})))
function patch(index:number, value:Partial<FarmTarget>) {emit('update:modelValue',props.modelValue.map((item,i)=>i===index?{...item,...value}:item))}
function add(){emit('update:modelValue',[...props.modelValue,{category:'character_exp',target_name:'',stage:1,runs:1}])}
function remove(index:number){emit('update:modelValue',props.modelValue.filter((_,i)=>i!==index))}
</script>
<template>
  <div class="target-list">
    <div v-for="(target,index) in modelValue" :key="index" class="target-row">
      <label>材料类型<NSelect :value="target.category" :options="options" @update:value="value=>patch(index,{category:value})"/></label>
      <label>目标名称（可选）<NInput :value="target.target_name" :maxlength="80" placeholder="填写游戏中的名称" @update:value="value=>patch(index,{target_name:value})"/></label>
      <label>列表序号<NInputNumber :value="target.stage" :min="1" :max="30" @update:value="value=>patch(index,{stage:value??1})"/></label>
      <label>领奖次数<NInputNumber :value="target.runs" :min="1" :max="50" @update:value="value=>patch(index,{runs:value??1})"/></label>
      <NButton quaternary type="error" @click="remove(index)">移除</NButton>
    </div>
    <p v-if="!modelValue.length" class="helper">暂无目标。</p>
    <NButton size="small" dashed :disabled="modelValue.length>=20" @click="add">＋ 添加目标</NButton>
  </div>
</template>
<style scoped>
.target-row{display:grid;grid-template-columns:1.3fr 1.8fr 100px 110px auto;align-items:end;gap:10px;margin-bottom:12px}.target-row label{display:grid;gap:5px;font-size:12px;color:var(--muted,#656b74);min-width:0}
@media(max-width:1000px){.target-row{grid-template-columns:1fr 1fr}.target-row>button{justify-self:start}}
@media(max-width:500px){.target-row{grid-template-columns:1fr}.target-row{padding-bottom:16px;border-bottom:1px solid #e8eaed}}
</style>
