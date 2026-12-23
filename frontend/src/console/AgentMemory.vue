<script setup lang="ts">
import { ref, watch } from 'vue'
import { idle, notice, request, session } from './wsClient'

type Ledger = {
  goal: string; turns: number; completed_count: number; completed_steps: string[]
  attempted_failures: [string, string, string][]; human_notes: string[]
  usage?: { calls: number; pictures: number; input_tokens: number; reported: number; planner_calls?: number; planner_input_tokens?: number }
}
type Playbook = {
  name: string; title: string; description: string; tags: string[]; notes: string[]
  linked_demo: string | null; verified_count: number
}
const ledger = ref<Ledger>(), books = ref<Playbook[]>([])
const busy = ref(false), title = ref(''), open = ref(false)

async function list() {
  try { books.value = await request<Playbook[]>('agent_playbooks_list') }
  catch (e) { notice(e) }
}
watch([() => session.connected, open], ([connected, visible]) => {
  if (connected && visible) void list()
  if (!connected) { books.value = []; ledger.value = undefined }
})
watch([() => session.connected, () => session.messages], async ([connected]) => {
  if (!connected) return
  try { ledger.value = await request<Ledger>('agent_ledger') }
  catch (e) { notice(e) }
}, { immediate: true })
watch(() => ledger.value?.goal, () => { title.value = '' })

async function update(book?: Playbook) {
  if (!idle.value || busy.value) return
  const label = title.value || ledger.value?.goal.slice(0, 80)
  if (!window.confirm(book ? `删除本机经验「${book.title}」？` :
    `已核实目标成功？保存「${label}」的目标、工具链和人工提示，后续相关目标会把经验发给所选模型。`)) return
  busy.value = true
  try {
    if (book) await request('agent_playbook_delete', { name: book.name })
    else await request('agent_playbook_distill', { name: `note-${Date.now().toString(36)}`, title: label })
    title.value = ''
    notice(book ? '经验已删除' : '经验已保存到本机')
    await list()
  } catch (e) { notice(e) }
  finally { busy.value = false }
}
</script>

<template>
  <details class="memory" @toggle="open = ($event.target as HTMLDetailsElement).open">
    <summary>经验与记忆 · 已完成 {{ ledger?.completed_count || 0 }} 步 · 失败 {{ ledger?.attempted_failures.length || 0 }} 项</summary>
    <div class="stack">
      <template v-if="ledger?.goal">
        <p>当前目标 · {{ ledger.goal }}</p>
        <p v-if="ledger.usage">本轮请求 {{ ledger.usage.calls || 0 }} 次 · 发送 {{ ledger.usage.pictures || 0 }} 张图
          <template v-if="ledger.usage.reported"> · {{ ledger.usage.reported }} 次返回共 {{ ledger.usage.input_tokens.toLocaleString() }} 输入 token（含文字）</template>
        </p>
        <p v-if="ledger.usage?.planner_calls">其中 Planner {{ ledger.usage.planner_calls }} 次 · Worker {{ ledger.usage.calls - ledger.usage.planner_calls }} 次
          <template v-if="ledger.usage.planner_input_tokens != null"> · 规划已报告 {{ ledger.usage.planner_input_tokens.toLocaleString() }} 输入 token</template>
        </p>
        <small>直接看图每次只发最新全图，文字带最近 10 条记录和摘要。完整记录只在本次会话保留最近 240 条。</small>
        <p v-for="(step, i) in ledger.completed_steps" :key="i">{{ step }}</p>
        <p v-for="([tool, args, reason], i) in ledger.attempted_failures" :key="i" class="warning">
          避免重试：<code>{{ tool }} {{ args }}</code> · {{ reason }}
        </p>
        <p v-for="(note, i) in ledger.human_notes" :key="i">人工纠偏 / 审批：{{ note }}</p>
        <input v-model.trim="title" maxlength="80" aria-label="经验标题" placeholder="经验标题（默认使用目标）" />
        <button :disabled="!idle || busy || session.status.agent_paused || !ledger.completed_count" @click="update()">沉淀当前对话为经验</button>
      </template>
      <small v-else>暂无目标。清空对话不会删除已保存的经验。</small>
      <div class="row"><strong class="flex">本机经验 · {{ books.length }}</strong>
        <button :disabled="!session.connected || busy" @click="list">刷新列表</button>
      </div>
      <small>仅作参考，不自动执行或代替审批。</small>
      <details v-for="book in books" :key="book.name">
        <summary>{{ book.title }}</summary>
        <div class="stack">
          <p>{{ book.description }}</p>
          <small>核实 {{ book.verified_count }} 次 · {{ book.name }} {{ book.tags.join(' · ') }}</small>
          <p v-if="book.linked_demo">关联示范：{{ book.linked_demo }}</p>
          <p v-for="(note, i) in book.notes" :key="i">{{ note }}</p>
          <button class="danger" :disabled="!idle || busy" @click="update(book)">删除经验</button>
        </div>
      </details>
    </div>
  </details>
</template>

<style scoped>
.memory { margin: 12px 0; overflow-wrap: anywhere }
</style>
