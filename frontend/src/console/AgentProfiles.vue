<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Check, LoaderCircle, Plus, Settings2, X } from 'lucide-vue-next'
import ModelPicker from './ModelPicker.vue'
import { useModelCatalog } from './useModelCatalog'
import { notice, request, session, type AgentProfile, type Effort, type Preset, type Profiles } from './wsClient'

const props = defineProps<{ launcher?: typeof request; disabled?: boolean; singleModel?: boolean }>()
const emit = defineEmits<{ saving: [pending: boolean] }>()
const send = props.launcher || request
const connected = computed(() => !!props.launcher || session.connected)
const running = computed(() => !props.launcher && session.status.agent?.running)
const feedback = ref('')
const profiles = ref<Profiles>({ profiles: [], presets: [], selected: '' })
type ModelRole = 'worker'|'planner'
const role = ref<ModelRole>('worker')
const selected = computed(() => props.launcher ? profiles.value.selected : session.status.agent?.id || '')
const plannerId = computed(() => props.launcher ? profiles.value.planner || '' : session.status.planner?.id || '')
const showPlanner = ref(false)
watch(plannerId, () => { showPlanner.value = false })
const active = computed(() => profiles.value.profiles.find(p => p.id === selected.value))
const planner = computed(() => profiles.value.profiles.find(p => p.id === plannerId.value))
const dialog = ref<HTMLDialogElement>()
const opened = ref(false), busy = ref(''), probe = ref(''), failure = ref('')
const key = ref(''), allowTailnet = ref(false)
const draft = ref({ id: '', name: '', kind: 'openai' as Preset['kind'], base_url: '', model: '', timeout: 20, effort: 'auto' as Effort })
const existing = computed(() => profiles.value.profiles.find(p => p.id === draft.value.id))
const borrowed = computed(() => role.value === 'planner' && !planner.value && !!existing.value)
function optionLabel(p: AgentProfile) {
  return p.effort === 'auto' || p.name.toLowerCase().endsWith(p.effort)
    ? p.name : p.name + ' · ' + p.effort
}
const enabled = computed(() => connected.value && !props.disabled && !busy.value)
const tailnetHttp = computed(() => /^http:\/\/100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}:\d+(?:\/|$)/i.test(draft.value.base_url))
const retained = computed(() => existing.value?.has_api_key && existing.value.kind === draft.value.kind
  && existing.value.base_url === draft.value.base_url.replace(/\/+$/, ''))
const endpoint = computed(() => {
  if (!opened.value || (tailnetHttp.value && !allowTailnet.value)) return null
  const { id, kind, base_url } = draft.value
  try {
    const url = new URL(base_url)
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
    if ((!local && !key.value.trim() && !retained.value) || url.search || url.hash || url.username || url.password) return null
    if (url.protocol !== 'https:' && !(url.protocol === 'http:' && (local || tailnetHttp.value))) return null
  } catch { return null }
  return { id, kind, base_url, api_key: key.value.trim(), allow_tailnet_http: allowTailnet.value }
})
const { models, loading, truncated, capable, error, refresh } = useModelCatalog(() => endpoint.value, send)
const picked = computed(() => models.value.find(row => row.id === draft.value.model))
const effortLabels: Record<Effort, string> = {
  auto: '默认', none: '关闭', minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '超高', max: '最高',
}
const efforts = computed<Effort[]>(() => {
  if (picked.value) return picked.value.efforts
  const { kind, model, base_url } = draft.value
  if (kind === 'anthropic') return ['low', 'medium', 'high', 'xhigh', 'max']
  if (kind === 'gemini') {
    if (/^gemini-3/i.test(model)) return /flash/i.test(model) ? ['minimal', 'low', 'medium', 'high'] : ['low', 'high']
    return /^gemini-4/i.test(model) ? ['low', 'medium', 'high'] : []
  }
  if (/^https:\/\/api\.deepseek\.com(\/|$)/i.test(base_url)) return ['none', 'low', 'high', 'max']
  return ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
})
const effortFormat = computed(() => picked.value?.effort_format ||
  (retained.value && existing.value?.model === draft.value.model ? existing.value.effort_format : 'reasoning_effort'))
const preset = computed(() => profiles.value.presets.find(p =>
  p.kind === draft.value.kind && p.base_url === draft.value.base_url)?.name || '')
const canSubmit = computed(() => enabled.value && !!endpoint.value && !!draft.value.model && !!draft.value.name
  && !(loading.value && draft.value.effort !== 'auto'))
const hint = computed(() => {
  if (loading.value) return '正在读取模型列表…'
  if (error.value) return error.value
  if (picked.value?.image === false || picked.value?.tools === false) return '此模型缺少图片输入或工具调用能力，请更换或测试连通。'
  if (!models.value.length) return '填写地址和密钥后自动读取，也可以手动输入。'
  const count = (truncated.value ? '已列出前 ' : '已读取 ') + models.value.length + ' 个模型'
  return capable.value ? count + '，其中 ' + capable.value + ' 个标明支持视觉与工具' : count + '，可测试图片与工具调用'
})

watch([() => draft.value.base_url, () => draft.value.kind], () => {
  allowTailnet.value = false
  key.value = ''
}, { flush: 'sync' })
watch([draft, key, allowTailnet], () => { probe.value = failure.value = '' }, { deep: true })
watch(efforts, options => {
  if (draft.value.effort !== 'auto' && !options.includes(draft.value.effort)) draft.value.effort = 'auto'
})
watch(models, rows => {
  if (!draft.value.model && rows.length === 1 && rows[0]?.image !== false && rows[0]?.tools !== false) {
    draft.value.model = rows[0]!.id
  }
})
function edit(p?: Preset | AgentProfile) {
  key.value = probe.value = failure.value = ''
  if (!p) return
  const { name, kind, base_url, model } = p
  draft.value = {
    name, kind, base_url, model, id: 'id' in p ? p.id : '', timeout: 'timeout' in p ? p.timeout : 20,
    effort: 'effort' in p ? p.effort : 'auto',
  }
  allowTailnet.value = 'allow_tailnet_http' in p && p.allow_tailnet_http
}
function choosePreset(name: string) {
  const item = profiles.value.presets.find(p => p.name === name)
  if (item) edit(item)
  else edit({ name: '自定义网关', kind: 'openai', base_url: '', model: '' })
}
async function open(target: ModelRole) {
  role.value = target
  edit((target === 'planner' && planner.value) || active.value || profiles.value.presets[0])
  if (borrowed.value) {
    draft.value.name = (draft.value.model + ' · Planner').slice(0, 60)
    draft.value.effort = 'high'
  }
  opened.value = true
  await nextTick()
  dialog.value?.showModal()
}
function close() {
  opened.value = false
  key.value = probe.value = failure.value = ''
  dialog.value?.close()
}
async function list() {
  try { profiles.value = await send<Profiles>('agent_profiles_list') }
  catch (e) { report(e) }
}
function report(value: unknown) {
  if (!props.launcher) notice(value)
  else feedback.value = value instanceof Error ? value.message : ''
}
watch([connected, () => props.launcher ? '' : selected.value + '/' + plannerId.value], ([online]) => {
  close()
  if (online && !busy.value) void list()
}, { immediate: true })
async function update(action: 'select'|'probe'|'save'|'duplicate'|'delete', id = '', target = role.value) {
  if (!enabled.value || (action === 'select' && !id && target !== 'planner')) return
  if (action === 'delete' && !window.confirm('删除这套本机模型档案及密钥？')) return
  busy.value = action
  emit('saving', true)
  probe.value = failure.value = ''
  try {
    const profile = { ...draft.value, api_key: key.value, allow_tailnet_http: allowTailnet.value, effort_format: effortFormat.value }
    if (action === 'probe') {
      const result = await send<{message: string}>('agent_profile_probe', id ? { id } : { profile })
      if (opened.value) probe.value = result.message
      else report(result.message)
    } else {
      if (action === 'duplicate' && profile.name === existing.value?.name) {
        profile.name = (profile.model + ' · ' + effortLabels[profile.effort]).slice(0, 60)
      }
      profiles.value = action === 'save' || action === 'duplicate'
        ? await send<Profiles>('agent_profile_save', { profile, role: target, duplicate: borrowed.value || action === 'duplicate' })
        : await send<Profiles>('agent_profile_' + action, { id, role: target })
      close()
      report(action === 'delete' ? '档案已删除' : target === 'planner' && !profiles.value.planner
        ? '已关闭 Planner' : running.value ? '已切换，下一次模型请求生效' : '模型档案已更新')
    }
  } catch (e) {
    if (opened.value) failure.value = e instanceof Error ? e.message : String(e)
    else report(e)
  } finally { busy.value = ''; emit('saving', false) }
}
function switchProfile(event: Event, targetRole: ModelRole) {
  const selector = event.target as HTMLSelectElement
  const target = selector.value
  // Keep showing the server selection if the new profile is invalid.
  selector.value = targetRole === 'planner' ? plannerId.value : selected.value
  void update('select', target, targetRole)
}
</script>

<template>
  <div class="row profiles">
    <span class="role-name" title="看图并操作键鼠">{{ !singleModel && plannerId ? 'Worker' : 'Agent' }}<small v-if="active">{{ active.effort }}</small></span>
    <div class="model-choice flex">
      <select aria-label="当前模型档案" :value="selected" :disabled="!enabled"
        :title="running ? '切换后从下一次模型请求生效' : active?.model" @change="switchProfile($event, 'worker')">
        <option value="" disabled>{{ !selected && session.status.agent ? session.status.agent.model : '选择视觉模型' }}</option>
        <option v-for="p in profiles.profiles" :key="p.id" :value="p.id">{{ optionLabel(p) }}</option>
        <template v-if="!launcher"><option value="settings">管理页 · 视觉大模型</option><option value="env">环境变量</option></template>
      </select>
    </div>
    <button type="button" :disabled="!enabled" @click="open('worker')"><Settings2 :size="15"/>模型配置</button>
    <button v-if="!singleModel && !plannerId" type="button" :disabled="!enabled" class="planner-toggle"
      aria-label="显示规划模型设置" :aria-expanded="showPlanner" title="可选的第二个模型，只提供规划建议，可能额外计费"
      @click="showPlanner = !showPlanner"><X v-if="showPlanner" :size="15"/><Plus v-else :size="15"/></button>
  </div>
  <div v-if="!singleModel && (plannerId || showPlanner)" class="row profiles">
    <span class="role-name" title="规划、纠偏与核对进度，不操控键鼠">Planner<small v-if="planner">{{ planner.effort }}</small></span>
    <div class="model-choice flex">
      <select aria-label="规划模型档案" :value="plannerId" :disabled="!enabled"
        :title="planner ? planner.model + ' · 只给建议，不操控键鼠' : '开启后会额外发送脱敏画面，可能计费'"
        @change="switchProfile($event, 'planner')">
        <option value="">关闭规划</option>
        <option v-for="p in profiles.profiles" :key="p.id" :value="p.id">{{ optionLabel(p) }}</option>
      </select>
    </div>
    <button type="button" :disabled="!enabled" @click="open('planner')"><Settings2 :size="15"/>规划配置</button>
  </div>
  <small v-if="launcher" class="description" aria-live="polite" :class="{error: feedback}">
    {{ feedback || active?.model || '可提前配置，启动游戏后也能切换。' }}
    <template v-if="!feedback && planner"> · 规划会额外发送脱敏全图，可能计费。</template>
  </small>
  <dialog ref="dialog" aria-labelledby="profile-title" @cancel.prevent="close" @click.self="close">
    <form v-if="opened" aria-label="模型配置" @submit.prevent="update('save')">
      <div class="row sheet-head">
        <strong class="flex" id="profile-title">{{ role === 'planner' ? '配置 Planner' : existing ? '编辑模型' : '添加模型' }}</strong>
        <button v-if="existing" :disabled="!!busy" class="quiet" type="button" @click="choosePreset('')"><Plus :size="14"/>新建档案</button>
        <button type="button" class="quiet icon" @click="close" aria-label="关闭模型配置"><X :size="17"/></button>
      </div>
      <fieldset :disabled="!!busy">
        <small v-if="role === 'planner'">规划模型只给出路线建议和验收依据。{{ borrowed ? '已沿用执行模型的地址和密钥，将单独保存规划档案。' : '' }}会额外发送脱敏全图，可能计费。</small>
        <button v-if="role === 'worker' && selected && !active" type="button" :disabled="!enabled" @click="update('probe', selected)">测试当前{{ selected === 'env' ? '环境变量' : '管理页' }}配置</button>
        <div class="pair">
          <label v-if="!existing">服务商<select :value="preset" @change="choosePreset(($event.target as HTMLSelectElement).value)">
            <option value="">自定义</option>
            <option v-for="p in profiles.presets" :key="p.name" :value="p.name">{{ p.name }}</option>
          </select></label>
          <label v-else>档案名称<input v-model.trim="draft.name" maxlength="60" required /></label>
          <label>接口协议<select v-model="draft.kind"><option value="openai">OpenAI 兼容</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select></label>
        </div>
        <label>Base URL<input v-model.trim="draft.base_url" type="url" maxlength="512" required autocomplete="off" spellcheck="false" placeholder="https://example.com/v1" /></label>
        <label v-if="tailnetHttp" class="trust warning">
          <input v-model="allowTailnet" type="checkbox" required />
          我已核实此地址通过可信 Tailscale 隧道连接，允许使用 HTTP。
        </label>
        <label>API Key<input v-model="key" type="password" maxlength="4096" autocomplete="new-password"
          :placeholder="retained ? '已加密保存，留空沿用' : '更换接口需重填，本机模型可留空'" /></label>
        <div class="model-field">
          <label for="model-id">模型 ID</label>
          <ModelPicker v-model="draft.model" :models="models" :loading="loading" :can-refresh="!!endpoint" @refresh="refresh"/>
          <small role="status" :class="{ warning: error || picked?.image === false || picked?.tools === false }">{{ hint }}</small>
        </div>
        <div class="pair">
          <label>推理强度<select v-model="draft.effort" :disabled="!efforts.length">
            <option value="auto">默认</option>
            <option v-for="level in efforts" :key="level" :value="level">{{ effortLabels[level] }} · {{ level }}</option>
          </select></label>
          <label>首段超时（秒）<input v-model.number="draft.timeout" type="number" min="2" max="180" step="0.1" required /></label>
        </div>
        <small>收到首段后，连续 {{ Math.max(30, Number(draft.timeout) || 0) }} 秒没有新内容才中止。持续返回时可超过首段时限。</small>
        <label v-if="!existing">档案名称<input v-model.trim="draft.name" maxlength="60" required /></label>
      </fieldset>
      <div class="sheet-end">
        <small v-if="failure" class="error" role="alert">{{ failure }}</small>
        <small v-else-if="probe" class="live row" role="status"><Check :size="14"/>{{ probe }}</small>
        <small v-else-if="running">切换后从下一次模型请求生效。测试仅发送合成图片，可能计费。</small>
        <small v-else>测试会发送一张合成色块图，可能产生模型费用。</small>
        <div class="row">
          <button v-if="existing && !borrowed && !running" type="button" class="quiet remove" :disabled="!enabled" @click="update('delete', draft.id)">删除</button>
          <span class="spacer"/>
          <button type="button" :disabled="!canSubmit" @click="update('probe')"><LoaderCircle v-if="busy === 'probe'" :size="14" class="spin"/>测试连通</button>
          <button v-if="existing && !borrowed" type="button" :disabled="!canSubmit" @click="update('duplicate')">另存并选用</button>
          <button class="primary" :disabled="!canSubmit">保存并选用</button>
        </div>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.planner-toggle { padding-inline: 8px }
.role-name { flex: 0 0 48px; font-size: 12px; font-weight: 550; line-height: 1.35; color: var(--ink) }
.role-name small { display: block; font-size: 11px; font-weight: 400; color: var(--muted) }
.profiles + .profiles { margin-top: 0 }
.model-choice select { width: 100%; min-width: 0; text-overflow: ellipsis }
dialog {
  background: var(--panel); color: var(--ink); padding: 0; width: min(478px, calc(100vw - 24px));
  max-width: none; max-height: calc(100dvh - 32px); border-radius: 12px; border: 1px solid var(--line);
  box-shadow: 0 18px 64px #0006; overscroll-behavior: contain;
}
dialog::backdrop { background: rgb(5 8 12 / 62%) }
@media (prefers-reduced-motion: no-preference) {
  dialog[open] { animation: enter .15s ease-out }
  @keyframes enter { from { opacity: 0; transform: translateY(4px) } }
}
.sheet-head { padding: 13px 16px 13px 22px; border-bottom: 1px solid var(--edge); font-size: 16px }
fieldset { margin: 0; padding: 17px 22px; border: 0; display: grid; min-width: 0; gap: 13px }
label, .model-field { display: grid; min-width: 0; gap: 5px; font-size: 12px; font-weight: 500; color: var(--ink) }
label input, label select { width: 100%; font-weight: 400; height: 36px }
.pair { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 12px }
.trust { display: flex; align-items: start; gap: 5px; font-weight: 400; color: var(--warn) }
.trust input { width: 14px; height: 14px; flex: none }
small { font-size: 12px; font-weight: 400 }
.sheet-end { display: grid; gap: 11px; padding: 13px 22px 17px; border-top: 1px solid var(--edge) }
.sheet-end .remove { color: var(--danger) }
.sheet-end .row { flex-wrap: wrap }
.description { color: var(--muted); overflow-wrap: anywhere; display: block; margin-top: 7px }
.description.error { color: var(--danger) }
@media (max-width: 480px) {
  .sheet-head, fieldset, .sheet-end { padding: 12px 14px }
  .sheet-end button { padding-inline: 8px }
}
</style>
