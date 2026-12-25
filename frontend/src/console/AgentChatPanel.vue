<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  ArrowUp, Check, ChevronRight, CircleAlert, Infinity as Unlimited,
  LoaderCircle, MessageSquare, Square, Trash2, X,
} from 'lucide-vue-next'
import AgentProfiles from './AgentProfiles.vue'
import AgentText from './AgentText.vue'
import { idle, modes, notice, phases, request, sendGoal, session, toolLabels, type Mode, type ToolMode } from './wsClient'

const mode = ref<Mode>('auto_play'), steps = ref(8), text = ref(''), note = ref('')
const transcript = ref<HTMLElement>(), pending = ref(false)
const advancedOpen = ref(false)
const vision = ref<'native'|'compact'|'som'>('native')
const toolMode = ref<ToolMode>('concise'), visualWindow = ref(4), allowCombat = ref(false)
watch(toolMode, value => { if (value === 'concise' && vision.value === 'som') vision.value = 'native' })
const unlimited = ref<Record<Mode, boolean>>({ suggest: false, step: false, copilot: false, auto_play: true })
const continuous = computed(() => unlimited.value[mode.value])
const agent = computed(() => session.status.agent)
const running = computed(() => !!agent.value?.running)
const concise = computed(() => {
  const selected = running.value ? session.status.agent_tool_mode ?? toolMode.value : toolMode.value
  return selected === 'concise'
})
const planner = computed(() => concise.value ? undefined : session.status.planner)
const verdicts = { guide: '路线', reroute: '改道', stop: '建议停止', verified: '已核对' }
const paused = computed(() => session.status.agent_paused)
const progress = computed(() => agent.value?.progress)
const phaseTime = ref(0)
watch(() => running.value && progress.value && [progress.value.step, progress.value.phase].join('/'), (phase, _, onCleanup) => {
  phaseTime.value = 0
  if (!phase || typeof window === 'undefined') return
  const start = performance.now()
  const timer = window.setInterval(() => { phaseTime.value = Math.floor((performance.now() - start) / 1000) }, 500)
  onCleanup(() => window.clearInterval(timer))
}, { immediate: true })
const approval = computed(() => session.messages.find(m => m.pending_approval && m.id === session.status.approval_id))
const decision = ref<HTMLElement>()
watch(approval, async current => {
  if (current) {
    await nextTick()
    decision.value?.scrollIntoView({ block: 'nearest' })
  }
})
const movement = computed(() => {
  const { tool_name, tool_args: args } = approval.value ?? {}
  if (!args) return ''
  if (tool_name === 'walk_to_point') return '用方向键走向画面中的落脚点 (' + args.x + ', ' + args.y + ')'
  if (tool_name === 'follow_route') return (args.guide === 'marker' ? '跟随金色圆点' : '跟随黄线或蓝线') + ' · 持续至多 ' + Number(args.duration_ms ?? 12000) / 1000 + ' 秒'
  if (tool_name === 'move_direction') {
    if (Array.isArray(args.follow) && args.follow.length) {
      return [args, ...args.follow].map(p => String(p.direction).toUpperCase() + ' ' + p.duration_ms + ' ms' +
        (p.sprint ? ' 冲刺' : '') + (p.jump ? ' 跳跃' : '') + (p.turn_deg ? ' 转向 ' + p.turn_deg + '°' : p.camera_dx ? ' 转向 ' + p.camera_dx + ' px' : '')).join(' → ')
    }
    const turn = Number(args.camera_dx)
    const labels: Record<string, string> = { w: '前进', s: '后退', a: '左移', d: '右移', wa: '左前', wd: '右前', sa: '左后', sd: '右后' }
    const key = String(args.direction)
    return [labels[key], key.toUpperCase(), args.duration_ms + ' ms', args.sprint ? '冲刺' : '', args.jump ? '跳跃' : '',
      args.turn_deg ? '转向 ' + args.turn_deg + '°' : turn ? '同时' + (turn > 0 ? '右转 ' : '左转 ') + Math.abs(turn) + ' px' : ''].filter(Boolean).join(' · ')
  }
  if (tool_name === 'turn_camera') return '鼠标位移 · 水平 ' + args.dx + ' · 垂直 ' + args.dy + '（右、下为正）'
  if (tool_name === 'turn_camera_angle') return '按角度转向 · 水平 ' + args.yaw_deg + '° · 垂直 ' + (args.pitch_deg ?? 0) + '°'
  if (tool_name === 'scroll') return (args.direction === 'down' ? '向下' : '向上') + '滚动 ' + args.notches + ' 格'
  if (tool_name === 'drag') return '从 (' + args.start_x + ', ' + args.start_y + ') 拖到 (' + args.end_x + ', ' + args.end_y + ')'
  if (tool_name === 'scroll_to_text') return '翻页查找「' + args.query + '」，不点击'
  return ''
})
const goal = computed(() => session.goal || [...session.messages].reverse().find(m => m.kind === 'goal')?.text)
const canStart = computed(() => idle.value || (
  session.connected && session.status.ready && session.status.checking_idle && !session.status.active && !running.value
))
const canSend = computed(() => session.connected && agent.value && (running.value || canStart.value) && !pending.value)
const descriptions = {
  suggest: '只看画面并回答，不发送键鼠输入。',
  step: '每次操作前都先问你。',
  copilot: '自动移动和转向，中风险操作先问你。',
  auto_play: '自动托管移动、对话和战斗。不弹审批，可能消耗游戏资源。',
}
watch(() => session.status.approval_id, () => { note.value = '' })
// A target started in another tab must not overwrite this composer's defaults.
watch(() => session.status.agent_paused, paused => {
  if (!paused) return
  const s = session.status
  if (s.agent_mode) mode.value = s.agent_mode
  toolMode.value = s.agent_tool_mode ?? 'concise'
  visualWindow.value = s.agent_visual_window ?? 4
  allowCombat.value = !!s.agent_allow_combat
  if (mode.value !== 'suggest') unlimited.value[mode.value] = s.agent_max_steps === null
  if (s.agent_max_steps) steps.value = s.agent_max_steps
  vision.value = s.agent_use_som ? 'som' : s.agent_compact_vision ? 'compact' : 'native'
}, { immediate: true })
watch(() => session.messages, async (messages, previous) => {
  const el = transcript.value
  if (!el) return
  const stick = !previous.length || el.scrollHeight - el.scrollTop <= el.clientHeight + 60 || messages.at(-1)?.role === 'user'
  await nextTick()
  if (stick) el.scrollTop = el.scrollHeight
})
async function send(resume = false) {
  if (!canSend.value || (!resume && !text.value.trim())) return
  if (!continuous.value && !running.value && !resume && (!Number.isInteger(steps.value) || steps.value < 1 || steps.value > 30)) {
    notice('请输入 1 到 30 之间的整数步数', true); return
  }
  pending.value = true
  const submitted = text.value
  try {
    const steer = running.value
    await sendGoal(submitted, mode.value, continuous.value ? null : steps.value, resume, vision.value === 'som', vision.value === 'compact', {
      tool_mode: toolMode.value, visual_window: vision.value === 'som' ? 1 : visualWindow.value,
      allow_combat: concise.value && allowCombat.value,
    })
    if (steer && running.value && progress.value?.phase !== 'holding') notice('已收到，下一步将按补充要求观察')
    if (text.value === submitted) text.value = ''
  } catch (e) { notice(e) }
  finally { pending.value = false }
}
async function approve(approved: boolean) {
  if (!approval.value || pending.value) return
  pending.value = true
  try { await request('agent_approval', { approval_id: approval.value.id, approved, text: note.value.trim() }) }
  catch (e) { notice(e) }
  finally { pending.value = false }
}
function clear() {
  if (window.confirm('清空本会话对话和暂停目标？')) request('agent_clear').catch(notice)
}
function stop() { request('agent_stop').catch(notice) }
</script>

<template>
  <section class="agent-chat">
    <div v-if="agent" class="agent-model-line">
      <span class="ellipsis flex" :title="agent.model + ' · ' + agent.host">{{ agent.model }} · {{ agent.host }}</span>
      <small v-if="planner?.busy" class="planning"><LoaderCircle :size="12" class="spin"/>Planner · {{ planner.reason }}</small>
      <small v-else-if="planner?.failed && running" class="warning">Worker 独立执行</small>
      <small v-else title="目标、对话、工具结果及遮挡后的游戏画面将发送给所选服务">{{ planner ? '双模型可能分别计费' : '发送画面可能计费' }}</small>
      <button type="button" class="quiet" @click="advancedOpen = !advancedOpen">{{ advancedOpen ? '收起设置' : '切换/设置' }}</button>
    </div>
    <details class="advanced-fold" :open="advancedOpen" @toggle="advancedOpen = ($event.target as HTMLDetailsElement).open">
      <summary>模型与高级设置<small v-if="!running"> · {{ toolMode === 'concise' ? '简洁' : '经典' }} · {{ vision === 'som' ? '视觉编号' : visualWindow + ' 帧' }}</small></summary>
      <div class="stack">
        <AgentProfiles :single-model="concise" />
        <div v-if="!running" class="row tool-mode">
          <select class="flex" v-model="toolMode" aria-label="工具模式">
            <option value="concise">简洁模式</option>
            <option value="classic">经典技能模式</option>
          </select>
          <select v-if="vision !== 'som'" v-model.number="visualWindow" class="compact" aria-label="视觉窗口" title="含当前全图，历史帧缩至 640 像素宽">
            <option v-for="n in 6" :key="n" :value="n">看 {{ n }} 帧</option>
          </select>
          <label v-if="concise" title="允许调用本地自动战斗技能"><input type="checkbox" v-model="allowCombat">战斗辅助</label>
        </div>
        <div v-if="!running" class="row tool-mode">
          <select v-model="vision" aria-label="看图方式" class="flex"
            title="当前画面使用脱敏原图或 720p。经典技能模式可切换视觉编号。">
            <option value="native">直接看图</option>
            <option value="compact">省流 720p</option>
            <option v-if="!concise" value="som">视觉编号</option>
          </select>
          <button v-if="mode !== 'suggest'" class="vision-toggle" title="持续执行取消每轮步数和五分钟时限，可随时停止或按 F8" aria-label="持续执行"
            :aria-pressed="continuous" @click="unlimited[mode] = !continuous">
            <Unlimited :size="15"/>{{ continuous ? '不限步数' : '限步数' }}
          </button>
          <label v-if="!continuous" class="step-limit"><input type="number" v-model.number="steps" aria-label="步数上限" min="1" max="30"> 步</label>
        </div>
      </div>
    </details>
    <div v-if="session.messages.length" class="row conversation-head">
      <strong class="ellipsis flex" :title="goal">{{ goal || '本轮记录' }}</strong>
      <button v-if="!running" title="清空对话" aria-label="清空对话" class="icon quiet" :disabled="!idle" @click="clear"><Trash2 :size="15"/></button>
      <button v-else class="danger small-stop" :disabled="!session.connected" @click="stop"><Square :size="12" fill="currentColor"/>停止 Agent</button>
    </div>
    <div class="conversation" ref="transcript" role="log" aria-label="游戏 Agent 对话">
      <div v-if="!agent && !session.messages.length" class="empty-chat">
        <strong>还没有配置视觉模型</strong>
        <p>展开上方「模型与高级设置」，测试连通后保存并选用。</p>
        <button type="button" @click="advancedOpen = true">打开模型设置</button>
      </div>
      <template v-for="(m, i) in session.messages" :key="m.id">
        <div v-if="m.kind === 'plan' && m.plan" class="plan-receipt">
          <div class="row">
            <strong>Planner · {{ m.review }}</strong>
            <span class="spacer"/>
            <small>第 {{ m.plan.based_on_step }} 步<template v-if="m.duration_ms"> · {{ (m.duration_ms / 1000).toFixed(1) }} 秒</template></small>
          </div>
          <p><span>{{ verdicts[m.plan.verdict] }}</span>{{ m.plan.stage }}</p>
          <ol v-if="m.plan.route.length"><li v-for="(part, n) in m.plan.route" :key="n">{{ part }}</li></ol>
          <details>
            <summary>依据与验收条件</summary>
            <p>现场 · {{ m.plan.evidence }}</p>
            <p>验收 · {{ m.plan.checkpoint }}</p>
          </details>
        </div>
        <template v-else-if="m.kind === 'approval_request' || m.kind === 'question'">
          <div v-if="!m.pending_approval" class="bubble system">{{ m.kind === 'question' ? m.text : '已询问 · ' + (toolLabels[m.tool_name || ''] || m.tool_name) }}</div>
        </template>
        <div v-else-if="m.tool_name === 'finish_task' && m.tool_result?.ok" class="bubble assistant final-report">
          <small><Check :size="14"/>Agent 汇报</small><AgentText :text="m.text"/>
        </div>
        <div v-else-if="m.kind === 'interrupted' && !m.tool_result" class="bubble interruption" role="status">
          <small><CircleAlert :size="14"/>{{ toolLabels[m.tool_name || ''] || m.tool_name }} · 操作中断</small>
          {{ m.text }}
        </div>
        <template v-else-if="m.kind === 'status' && session.messages[i-1]?.kind === 'interrupted' && session.messages[i-1]?.text.endsWith(m.text)" />
        <details v-else-if="m.tool_result || (m.kind === 'tool_call' && running && session.messages.slice(i+1).every(n => ['plan','planner_notice','progress'].includes(n.kind)))" class="receipt"
          :open="m.kind === 'suggestion' || !!m.tool_result?.data.steps">
          <summary>
            <span class="row receipt-head">
              <LoaderCircle v-if="!m.tool_result" :size="14" class="spin"/>
              <Check v-else-if="m.tool_result.ok" :size="14" class="live"/>
              <CircleAlert v-else class="warning" :size="14"/>
              <span class="flex">{{ toolLabels[m.tool_name || ''] || m.tool_name }}</span>
              <small v-if="m.thumbnail" class="frame-label">{{ m.tool_result?.data.unchanged ? '画面变化小' : '查看画面' }}</small>
              <span v-if="m.tool_level === 'L2'" class="skill-tag">L2 本地技能</span>
              <small v-if="!m.tool_result">{{ progress ? phases[progress.phase] : '准备中' }}</small>
              <small v-else-if="m.duration_ms != null" title="从工具开始到返回，含等待">工具 {{ m.duration_ms >= 1000 ? (m.duration_ms / 1000).toFixed(1) + ' 秒' : m.duration_ms + ' ms' }}</small>
              <ChevronRight class="chevron" :size="14"/>
            </span>
            <p v-if="m.text" :class="{warning: m.tool_result?.ok === false}">{{ m.text }}</p>
          </summary>
          <img v-if="m.thumbnail" class="receipt-frame" :src="'data:image/jpeg;base64,' + m.thumbnail"
            alt="动作后的脱敏游戏画面" loading="lazy" decoding="async" width="640" height="360">
          <small v-if="m.first_ms != null && m.model_ms != null" class="timings">
            首段 {{ (m.first_ms / 1000).toFixed(1) }} 秒 · 模型共 {{ (m.model_ms / 1000).toFixed(1) }} 秒
            <template v-if="m.reasoning_tokens != null"> · 推理 {{ m.reasoning_tokens }} token</template>
          </small>
          <ol v-if="m.tool_result?.data.steps" class="batch" aria-label="微批子步骤">
            <li v-for="(step, n) in m.tool_result.data.steps" :key="n" :class="{warning: !step.ok}">
              <span>{{ n + 1 }}. {{ step.ok ? '完成' : step.mutated ? '待核实' : '停止' }}</span>
              <span class="flex"><code>{{ step.tool }}</code><br>{{ step.summary }}</span>
              <small>{{ step.duration_ms }} ms</small>
            </li>
          </ol>
          <component v-else :is="m.thumbnail ? 'details' : 'div'" class="receipt-data">
            <summary v-if="m.thumbnail">参数与回执数据</summary>
            <pre>{{ m.tool_name }} {{ JSON.stringify(m.tool_args, null, 2) }}</pre>
            <pre v-if="m.tool_result">{{ JSON.stringify(m.tool_result.data, null, 2) }}</pre>
          </component>
        </details>
        <div v-else-if="m.kind !== 'tool_call'" class="bubble" :class="[m.role, m.kind]">
          <small v-if="m.role === 'assistant'">{{ planner ? 'Worker' : 'Agent' }} <span v-if="m.duration_ms"><template v-if="m.first_ms != null">首段 {{ (m.first_ms/1000).toFixed(1) }} 秒 · </template>模型 {{ (m.duration_ms/1000).toFixed(1) }} 秒</span></small>
          <small v-if="m.kind === 'steer'">中途纠偏</small><AgentText v-if="m.role === 'assistant'" :text="m.text"/><template v-else>{{ m.text }}</template>
        </div>
      </template>
    </div>
    <div v-if="approval" ref="decision" class="decision" role="group" aria-label="待确认的操作">
      <strong><MessageSquare :size="15"/> {{ approval.kind === 'question' ? '需要你回答' : '请求批准 · ' + (toolLabels[approval.tool_name || ''] || approval.tool_name) }}</strong>
      <p v-if="movement" :title="JSON.stringify(approval.tool_args)">{{ movement }}</p>
      <code v-else-if="approval.kind !== 'question'">{{ approval.tool_name }} {{ JSON.stringify(approval.tool_args) }}</code>
      <p class="approval-note">{{ approval.text }}</p>
      <input v-model="note" maxlength="300" :placeholder="approval.kind === 'question' ? '填写回复' : '说明原因或补充要求（可选）'" />
      <div class="row">
        <button :disabled="pending || !session.connected" @click="approve(false)"><X :size="14"/>拒绝并说明</button>
        <button class="primary flex" :disabled="pending || !session.connected || (approval.kind === 'question' && !note.trim())" @click="approve(true)"><Check :size="14"/>{{ approval.kind === 'question' ? '回复' : '允许此次' }}</button>
      </div>
    </div>
    <div v-if="paused" class="row warning paused-agent">
      <span class="flex">Agent 已暂停。{{ session.status.active ? '交还后不会自动续跑。' : `核对画面后按原等级（${modes[session.status.agent_mode || 'suggest']}）继续。` }}</span>
      <button :disabled="!canStart || !agent || pending" @click="send(true)">继续执行</button>
    </div>
    <small v-if="running && !approval && progress?.minimap" class="mode-note" aria-label="本步发给模型的小地图估读">
      本步估读 · {{ progress.minimap }}
    </small>
    <div v-if="running && !approval" class="run-phase" role="status">
      <LoaderCircle :size="14" class="spin"/>{{ session.status.checking_idle ? '目标已收到，等当前画面检查完成' : progress ? phases[progress.phase] : '准备中' }}<span v-if="phaseTime > 0">{{ phaseTime }} 秒</span>
      <span class="spacer"/><span v-if="progress">{{ session.status.agent_max_steps == null ? '不限步数 · 第 ' + progress.step : '第 ' + progress.step + ' / ' + session.status.agent_max_steps }} 步</span>
    </div>
    <div v-if="!running" class="autonomy" aria-label="自主等级">
      <button v-for="(title, key) in modes" :key="key" :aria-pressed="mode === key" :title="descriptions[key]" @click="mode = key">{{ title }}</button>
    </div>
    <small v-if="!running" class="mode-note">{{ mode === 'auto_play' ? '不弹审批，工具可直接消耗游戏资源。F8 急停。' : descriptions[mode] }}</small>
    <div class="composer" :class="{compact:approval}">
      <textarea v-model="text" :placeholder="progress?.phase === 'holding' ? '发送「停」或按 F8 立即松键' : running ? '中途纠偏，补充方向或要求…' : paused ? '补充说明后继续，或发送新目标…' : '输入本轮目标…'"
        :rows="running ? 1 : 2" maxlength="300" :disabled="!agent || !session.connected || session.status.active" @keydown.ctrl.enter.prevent="send()" @keydown.meta.enter.prevent="send()" />
      <div class="row composer-actions">
        <small v-if="running && !session.messages.length"><button class="danger" @click="stop">停止 Agent</button></small>
        <small v-else-if="running">急停请按 F8</small>
        <small v-else>Ctrl / ⌘ + Enter 发送</small>
        <span class="spacer" />
        <button class="primary" :disabled="!text.trim() || !canSend" title="Ctrl / ⌘ + Enter" @click="send()">{{ running ? '中途纠偏' : '发送目标' }}<ArrowUp :size="15"/></button>
      </div>
    </div>
  </section>
</template>
