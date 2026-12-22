<script setup lang="ts">
import { ref } from 'vue'
import { idle, notice, request, session } from './wsClient'

const source = ref('settings'), goal = ref('朝当前追踪标记步行，接近目标后停下。'), steps = ref(8)
const turns = ref<{ role: string; text: string }[]>([])
async function start(execute: boolean) {
  try {
    await request('agent_start', { request: { goal: goal.value.trim(), steps: steps.value, execute } })
    turns.value.push({ role: execute ? '执行' : '建议', text: goal.value })
  } catch (e) { notice(e) }
}
</script>

<template>
  <section class="stack">
    <div class="row"><strong>剧情与跑图</strong><small>实验功能</small></div>
    <div class="row">
      <select v-model="source" aria-label="模型配置来源" class="flex">
        <option value="settings">管理页 · 视觉大模型</option><option value="env">环境变量</option><option value="off">停用</option>
      </select>
      <button :disabled="!idle" @click="request('agent_config', {source}).then(() => notice('模型配置已更新')).catch(notice)">应用配置</button>
    </div>
    <template v-if="session.status.agent">
      <code>{{ session.status.agent.model }} · {{ session.status.agent.host }}</code>
      <p class="warning">建议和执行都会向上述服务发送目标与遮挡后的游戏画面，可能计费。请先回到大世界或普通对白，交还控制后再启动。</p>
      <div class="turns" role="log">
        <slot name="conversation" :turns="turns">
          <p v-for="(turn,i) in turns" :key="i"><strong>{{ turn.role }}</strong> · {{ turn.text }}</p>
          <p v-for="line in session.logs.filter(l => l.message.includes('Agent')).slice(-6)" :key="line.id">{{ line.message }}</p>
        </slot>
      </div>
      <label>本轮目标<textarea v-model="goal" rows="3" maxlength="300" /></label>
      <div class="row">
        <label>最多 <input type="number" v-model.number="steps" min="1" max="30"> 步</label>
        <button :disabled="!idle" @click="start(false)">只建议一步</button>
        <button class="primary" :disabled="!idle" @click="start(true)">执行本轮</button>
        <button class="danger" v-if="session.status.agent.running" @click="request('agent_stop').catch(notice)">停止 Agent</button>
      </div>
      <p v-if="session.status.agent_paused" class="warning">已保留中断目标。交还控制不会自动恢复，请核对现场。</p>
      <slot name="approval" v-if="session.status.state === 'AGENT_WAITING_APPROVAL'">
        <div class="row">等待审批 <button v-for="approved in [false, true]" :key="String(approved)" @click="request('agent_approval', {approved}).catch(notice)">{{ approved ? '允许' : '拒绝' }}</button></div>
      </slot>
    </template>
    <p v-else>选择已有配置并应用，无需重启诊断。仅启用面板不会发起模型请求。</p>
  </section>
</template>
