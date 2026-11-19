<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NInputNumber, NSelect } from 'naive-ui'
import type { FarmTarget } from './api'
const props = defineProps<{modelValue: FarmTarget[]; categories: Record<string,string>; names:Record<string,string[]>; automatic?:boolean}>()
const emit = defineEmits<{(e:'update:modelValue', value:FarmTarget[]):void}>()
const options = computed(()=>Object.entries(props.categories).map(([value,label])=>({value,label})))
function patch(index:number, value:Partial<FarmTarget>) {emit('update:modelValue',props.modelValue.map((item,i)=>i===index?{...item,...value}:item))}
function add(){emit('update:modelValue',[...props.modelValue,{category:'character_exp',target_name:'合订本',stage:1,runs:1}])}
function remove(index:number){emit('update:modelValue',props.modelValue.filter((_,i)=>i!==index))}
function move(index:number,offset:number){const targets=[...props.modelValue];[targets[index],targets[index+offset]]=[targets[index+offset]!,targets[index]!];emit('update:modelValue',targets)}
function names(target:FarmTarget){return [...new Set([...(props.names[target.category]||[]),...(target.target_name?[target.target_name]:[])])].map(value=>({value,label:value}))}
function category(index:number,value:FarmTarget['category']){patch(index,{category:value,target_name:(props.names[value]?.length===1?props.names[value]![0]:'')||'',stage:1})}
</script>
<template>
  <div class="target-list">
    <div v-for="(target,index) in modelValue" :key="index" class="target-row" :class="{automatic}">
      <label>副本类型<NSelect :value="target.category" :options="options" @update:value="category(index,$event)"/></label>
      <label>副本 / Boss 名称<NSelect :value="target.target_name||null" filterable tag :options="names(target)" placeholder="选择名称，也可输入完整名称" @update:value="value=>patch(index,{target_name:value})"/></label>
      <label v-if="!automatic">领奖次数<NInputNumber :value="target.runs" :min="1" :max="50" @update:value="value=>patch(index,{runs:value??1})"/></label>
      <div class="target-actions"><NButton size="small" quaternary :disabled="index===0" :aria-label="`上移第 ${index+1} 个目标`" @click="move(index,-1)">↑</NButton><NButton size="small" quaternary :disabled="index===modelValue.length-1" :aria-label="`下移第 ${index+1} 个目标`" @click="move(index,1)">↓</NButton><NButton quaternary type="error" @click="remove(index)">移除</NButton></div>
      <p v-if="target.category==='hunter'" class="target-note">音霸魔王已通过无头收容实测，每次领取消耗 60 体力。其余追猎目标可保存，当前执行时跳过。</p>
      <details v-if="!target.target_name" class="legacy-target"><summary>尚未选择名称 · 兼容旧列表位置 {{target.stage}}</summary><p>请优先选择完整名称；未修改的旧配置继续保留原位置，不自动猜测对应 Boss。</p><NInputNumber :value="target.stage" :min="1" :max="30" @update:value="value=>patch(index,{stage:value??1})"/></details>
    </div>
    <p v-if="!modelValue.length" class="helper">暂无目标。</p>
    <NButton size="small" dashed :disabled="modelValue.length>=20" @click="add">＋ 添加目标</NButton>
  </div>
</template>
<style scoped>
.target-list{container-type:inline-size}.target-row{display:grid;grid-template-columns:1.2fr 2fr 100px auto;align-items:end;gap:10px;margin-bottom:16px}.target-row.automatic{grid-template-columns:1.2fr 2fr auto}.target-actions{display:flex;gap:3px}.target-row label{display:grid;gap:5px;font-size:12px;color:var(--muted,#656b74);min-width:0}.target-note,.legacy-target{grid-column:1/-1;margin:0;font-size:12px;color:#8a662d;line-height:1.7}.legacy-target summary{cursor:pointer}.legacy-target .n-input-number{max-width:140px}
@container(max-width:700px){.target-row,.target-row.automatic{grid-template-columns:1fr 1fr}.target-actions{justify-self:start}}
@container(max-width:475px){.target-row,.target-row.automatic{grid-template-columns:1fr}.target-row{padding-bottom:16px;border-bottom:1px solid #e8eaed}}
</style>
