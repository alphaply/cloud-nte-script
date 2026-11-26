<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from './api'

const props = defineProps<{ accountId: string; label?: string }>()
const players = defineModel<string[]>({default: () => []})
const portraits = ref<Record<string,string>>({})
const error = ref('')
watch(() => props.accountId, async (id, _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  portraits.value = {}
  error.value = ''
  try {
    const result = await api<Record<string,string>>('/accounts/' + id + '/volleyball-players')
    if (active) portraits.value = result
  } catch (e) { if (active) error.value = (e as Error).message }
}, { immediate:true })
function toggle(id: string) {
  if (players.value.includes(id)) players.value = players.value.filter(p => p !== id)
  else if (players.value.length < 2) players.value = [...players.value, id]
}
</script>
<template>
  <fieldset><legend>{{ label || '账号参赛球员（选两名）' }}</legend>
    <p v-if="error">{{ error }}</p>
    <p v-else-if="!Object.keys(portraits).length">先手动运行一次排球模块。遇到空位时会保存选人画面的头像，之后在这里选两名并保存周计划。</p>
    <button v-for="(portrait,id,i) in portraits" :key="id" type="button"
      :aria-label="'球员 '+(i+1)" :aria-pressed="players.includes(id)"
      :disabled="players.length >= 2 && !players.includes(id)" @click="toggle(id)">
      <img alt="" width="40" height="40" :src="'data:image/png;base64,'+portrait"/>
      <span>{{ players.includes(id) ? '已选 '+(players.indexOf(id)+1) : '选取' }}</span>
    </button>
  </fieldset>
</template>
<style scoped>
fieldset{margin:12px 0;padding:10px;border:1px solid var(--border)}button{display:inline-grid;justify-items:center;margin:4px;padding:4px;cursor:pointer}button[aria-pressed=true]{outline:2px solid var(--accent)}button:disabled{opacity:.55}p,span{font-size:12px}
</style>
