<script setup lang="ts">
import { computed } from 'vue'
import { NFormItem, NInput, NInputNumber, NSwitch } from 'naive-ui'
import type { Task } from './api'
const props=defineProps<{task?:Task;modelValue:Record<string,any>}>()
const emit=defineEmits<{(e:'update:modelValue',value:Record<string,any>):void}>()
const fields=computed(()=>Object.entries(props.task?.params_schema.properties||{}).filter(([key])=>key!=='headed'))
const labels:Record<string,string>={timeout_seconds:'任务超时（秒）',character:'游戏内角色名称',observe_seconds:'视频观察时长（秒）',queue_timeout_seconds:'最长排队时间（秒）',enter_world:'从标题画面进入游戏',exercise_input:'发送菜单、移动和视角测试输入',allow_paid_time:'允许消耗已有付费时长'}
function update(key:string,value:unknown){emit('update:modelValue',{...props.modelValue,[key]:value})}
</script>
<template>
  <details v-if="fields.length" class="task-parameters"><summary>高级运行选项</summary>
    <p class="helper">日常步骤和副本使用该账号已保存的设置。</p>
    <NFormItem v-for="([key,field]) in fields" :key="key" :label="labels[key]||key">
      <NSwitch v-if="field.type==='boolean'" :value="modelValue[key]" @update:value="update(key,$event)"/>
      <NInputNumber v-else-if="field.type==='integer'" :value="modelValue[key]" :min="field.minimum" :max="field.maximum" style="width:100%" @update:value="update(key,$event)"/>
      <NInput v-else-if="field.type==='string'" :value="modelValue[key]" @update:value="update(key,$event)"/>
    </NFormItem>
  </details>
</template>
<style scoped>.task-parameters{margin:16px 0}summary{cursor:pointer;color:#667181;font-size:13px}</style>
