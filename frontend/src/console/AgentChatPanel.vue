<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Send, Trash2 } from 'lucide-vue-next'
import AgentProfiles from './AgentProfiles.vue'
import { idle, modes, notice, request, sendGoal, session, type Mode } from './wsClient'

const mode = ref<Mode>('suggest'), steps = ref(8), text = ref(''), note = ref('')
const transcript = ref<HTMLElement>(), pending = ref(false), useSom = ref(true)
const agent = computed(() => session.status.agent)
const running = computed(() => !!agent.value?.running)
const paused = computed(() => session.status.agent_paused)
const canSend = computed(() => session.connected && agent.value && (running.value || idle.value) && !pending.value)
const descriptions = {
  suggest: '只分析和建议，不发送游戏输入。', step: '每次发送输入前都需批准。',
  copilot: '自动导航与普通对白，其他输入逐次确认。', auto_play: '中风险动作也会自动执行，敏感操作仍需确认。',
}
watch(() => session.status.approval_id, () => { note.value = '' })
watch(() => session.status, s => {
  if (s.agent_mode) mode.value = s.agent_mode
  if (s.agent_max_steps) steps.value = s.agent_max_steps
  if (typeof s.agent_use_som === 'boolean') useSom.value = s.agent_use_som
}, { immediate: true })
watch(() => session.messages, async () => {
  await nextTick()
  if (transcript.value) transcript.value.scrollTop = transcript.value.scrollHeight
})
async function send(resume = false) {
  if (!canSend.value || (!resume && !text.value.trim())) return
  pending.value = true
  try {
    const steer = running.value
    await sendGoal(text.value, mode.value, steps.value, resume, useSom.value)
    if (steer) notice('纠偏已排队，将在下次决策前读取')
    text.value = ''
  } catch (e) { notice(e) }
  finally { pending.value = false }
}
function approve(approval_id: number, approved: boolean) {
  request('agent_approval', { approval_id, approved, text: note.value.trim() }).catch(notice)
}
function clear() {
  if (window.confirm('清空本会话对话和暂停目标？')) request('agent_clear').catch(notice)
}
</script>

<template>
  <section class="agent-chat">
    <AgentProfiles />
    <div class="row">
      <div class="autonomy flex" aria-label="自主等级">
        <button v-for="(title, key) in modes" :key="key" :aria-pressed="mode === key" :disabled="running"
          :title="descriptions[key]" @click="mode = key">{{ title }}</button>
      </div>
      <button title="清空对话" aria-label="清空对话" :disabled="!idle || !session.messages.length" @click="clear"><Trash2 :size="15" />清空</button>
    </div>
    <small v-if="agent" class="model-warning">{{ agent.model }} · {{ agent.host }}<br>将向该服务发送对话、工具回执及遮挡后的游戏画面，可能计费。</small>
    <div class="conversation" ref="transcript" role="log" aria-label="游戏 Agent 对话">
      <div v-if="!session.messages.length" class="empty-chat">
        <strong>{{ agent ? '想在当前画面做什么？' : '先选择或配置视觉模型' }}</strong>
        <p>{{ agent ? '例如：找到交谈提示，标注位置并等我确认。' : '支持本机服务和兼容网关。仅查看、编辑或切换档案不会调用模型。' }}</p>
      </div>
      <template v-for="(m, i) in session.messages" :key="m.id">
        <article v-if="m.kind === 'approval_request' || m.kind === 'question'" class="decision" :class="{waiting:m.pending_approval}">
          <strong><span v-if="m.tool_level === 'L2'" class="skill-tag">L2 本地技能</span>{{ m.kind === 'question' ? '需要你回答' : `请求批准 · ${m.tool_name}` }}</strong>
          <p>{{ m.text }}</p>
          <code v-if="m.kind !== 'question'">{{ JSON.stringify(m.tool_args) }}</code>
          <template v-if="m.pending_approval && session.status.approval_id === m.id">
            <input v-model="note" maxlength="300" :placeholder="m.kind === 'question' ? '填写回复' : '说明原因或补充要求（可选）'" />
            <div class="row">
              <button class="primary" :disabled="!session.connected || (m.kind === 'question' && !note.trim())" @click="approve(m.id,true)">{{ m.kind === 'question' ? '回复' : '允许此次' }}</button>
              <button :disabled="!session.connected" @click="approve(m.id,false)">拒绝并说明</button>
            </div>
          </template>
        </article>
        <details v-else-if="m.tool_result || (m.kind === 'tool_call' && i === session.messages.length - 1)" class="receipt"
          :open="m.kind === 'suggestion' || !!m.tool_result?.data.steps">
          <summary><strong v-if="m.tool_level === 'L2'" class="skill-tag">L2 本地技能</strong>
            <code>{{ m.tool_name }}</code> · {{ m.tool_result ? m.duration_ms + ' ms' : '处理中…' }}
            <p :class="{warning: m.tool_result?.ok === false}">{{ m.text }}</p>
          </summary>
          <ol v-if="m.tool_result?.data.steps" class="batch" aria-label="微批子步骤">
            <li v-for="(step, n) in m.tool_result.data.steps" :key="n" :class="{warning: !step.ok}">
              <span>{{ n + 1 }}. {{ step.ok ? '完成' : step.mutated ? '待核实' : '停止' }}</span>
              <span class="flex"><code>{{ step.tool }}</code><br>{{ step.summary }}</span>
              <small>{{ step.duration_ms }} ms</small>
            </li>
          </ol>
          <template v-else>
            <pre>{{ JSON.stringify(m.tool_args, null, 2) }}</pre>
            <pre v-if="m.tool_result">{{ JSON.stringify(m.tool_result.data, null, 2) }}</pre>
          </template>
        </details>
        <div v-else-if="m.kind !== 'tool_call'" class="bubble" :class="[m.role, m.kind]">
          <small v-if="m.role === 'assistant'">{{ m.kind === 'summary' ? '观察摘要' : 'Agent' }}</small>
          <small v-if="m.kind === 'steer'">中途纠偏</small>{{ m.text }}
        </div>
      </template>
    </div>
    <div v-if="paused" class="row warning paused-agent">
      <span class="flex">F8 / 人工接管已暂停。{{ session.status.active ? '交还后不会自动续跑。' : `核对现场后按原等级（${modes[session.status.agent_mode || 'suggest']}）继续。` }}</span>
      <button :disabled="!idle || !agent || pending" @click="send(true)">继续执行</button>
    </div>
    <div class="composer">
      <small>{{ running ? '纠偏将在下一步生效，紧急情况请按 F8。' : descriptions[mode] }}</small>
      <textarea v-model="text" :placeholder="running ? '中途纠偏…' : paused ? '补充说明后继续，或发送新目标…' : '输入本轮目标…'"
        rows="2" maxlength="300" :disabled="!canSend" @keydown.ctrl.enter.prevent="send()" @keydown.meta.enter.prevent="send()" />
      <div class="row">
        <button v-if="running" class="danger" :disabled="!session.connected" @click="request('agent_stop').catch(notice)">停止 Agent</button>
        <label v-else>上限 <input type="number" v-model.number="steps" min="1" max="30"> 步</label>
        <label title="为新目标的每帧标出可点击编号；继续执行沿用原设置">
          <input type="checkbox" v-model="useSom" :disabled="running">视觉编号
        </label>
        <span class="spacer" />
        <button class="primary" :disabled="!text.trim() || !canSend" @click="send()"><Send :size="14" />{{ running ? '中途纠偏' : '发送目标' }}</button>
      </div>
    </div>
  </section>
</template>
