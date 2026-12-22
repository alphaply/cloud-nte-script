<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Settings2, X } from 'lucide-vue-next'
import { idle, notice, request, session, type AgentProfile, type Preset, type Profiles } from './wsClient'

const profiles = ref<Profiles>({ profiles: [], presets: [], selected: '' })
const selected = computed(() => session.status.agent?.id || '')
const active = computed(() => profiles.value.profiles.find(p => p.id === selected.value))
const opened = ref(false), busy = ref(false), probe = ref('')
const key = ref('')
const draft = ref({ id: '', name: '', kind: 'openai' as Preset['kind'], base_url: '', model: '', timeout: 12 })
const existing = computed(() => profiles.value.profiles.find(p => p.id === draft.value.id))
const enabled = computed(() => idle.value && !busy.value)

function edit(p?: Preset | AgentProfile) {
  key.value = probe.value = ''
  if (!p) return
  const { name, kind, base_url, model } = p
  draft.value = { name, kind, base_url, model, id: 'id' in p ? p.id : '', timeout: 'timeout' in p ? p.timeout : 12 }
}
function close() { opened.value = false; key.value = probe.value = '' }
async function list() {
  try { profiles.value = await request<Profiles>('agent_profiles_list') }
  catch (e) { notice(e) }
}
watch([() => session.connected, selected], ([connected]) => {
  close()
  if (connected) void list()
})
watch(() => session.status.running, running => { if (running) close() })
async function update(action: 'select'|'probe'|'save'|'delete', id = '') {
  if (!enabled.value) return
  if (action === 'delete' && !window.confirm('删除这套本机模型档案及密钥？')) return
  busy.value = true
  probe.value = ''
  try {
    const profile = { ...draft.value, api_key: key.value }
    if (action === 'probe') {
      const result = await request<{message: string}>('agent_profile_probe', id ? { id } : { profile })
      if (opened.value) probe.value = result.message
      else notice(result.message)
    } else {
      profiles.value = await request<Profiles>('agent_profile_' + action, action === 'save' ? { profile } : { id })
      close()
      notice(action === 'delete' ? '档案已删除' : '模型档案已更新')
    }
  } catch (e) { notice(e) }
  finally { busy.value = false }
}
</script>

<template>
  <div class="row">
    <select class="flex" aria-label="当前模型档案" :value="selected" :disabled="!enabled"
      @change="update('select', ($event.target as HTMLSelectElement).value)">
      <option value="">未启用 · 选择模型档案</option>
      <option v-for="p in profiles.profiles" :key="p.id" :value="p.id">{{ p.name }} · {{ p.model }}</option>
      <option value="settings">管理页 · 视觉大模型</option><option value="env">环境变量</option>
    </select>
    <button :disabled="!enabled" @click="edit(active || profiles.presets[0]); opened = true"><Settings2 :size="14" />模型配置</button>
  </div>
  <form v-if="opened" class="profile-drawer stack" @submit.prevent="update('save')">
    <div class="row"><strong class="flex">{{ existing ? '编辑本机档案' : '新建本机档案' }}</strong>
      <button type="button" @click="close" aria-label="关闭模型配置"><X :size="16" /></button>
    </div>
    <div class="row" v-if="selected && !active">
      <button type="button" :disabled="!enabled" @click="update('probe', selected)">测试当前{{ selected === 'env' ? '环境变量' : '管理页' }}配置</button>
    </div>
    <div class="row templates">
      <button v-for="p in profiles.presets" :key="p.name" type="button" :disabled="busy" @click="edit(p)">＋ {{ p.name }}</button>
    </div>
    <label>档案名称<input v-model.trim="draft.name" maxlength="60" required /></label>
    <label>接口协议<select v-model="draft.kind"><option value="openai">OpenAI 兼容</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select></label>
    <label>Base URL<input v-model.trim="draft.base_url" type="url" maxlength="512" required /></label>
    <label>Model<input v-model.trim="draft.model" maxlength="128" placeholder="支持图片与工具调用的模型 ID" required /></label>
    <label>API Key<input v-model="key" type="password" maxlength="4096" autocomplete="new-password"
      :placeholder="existing?.has_api_key ? '已加密 · 同一接口留空保留' : '仅本地服务可留空'" /></label>
    <label>超时（秒）<input v-model.number="draft.timeout" type="number" min="2" max="20" required /></label>
    <small class="warning">更换接口需重填密钥。测试仅发送合成图片，不发送游戏画面，可能计费。</small>
    <small v-if="probe" class="live" role="status">{{ probe }}</small>
    <div class="row">
      <button type="button" :disabled="!enabled" @click="update('probe')">测试连通</button>
      <button v-if="existing" type="button" class="danger" :disabled="!enabled" @click="update('delete', draft.id)">删除</button>
      <button class="primary flex" :disabled="!enabled">保存并选用</button>
    </div>
  </form>
</template>
