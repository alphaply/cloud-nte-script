<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { NButton, NInput, NInputNumber, NSwitch, NAlert, NTag, useMessage } from 'naive-ui'
import { api, type VisionLLMConfig } from './api'

const props = withDefaults(defineProps<{ section?: 'general' | 'ai' | 'all' }>(), { section: 'all' })
const emit = defineEmits<{ saved: [] }>()
const message = useMessage()
const access = ref<{ enabled: boolean; startup_override: boolean | null; password_configured: boolean; environment_credentials: boolean }>({
  enabled: false,
  startup_override: null,
  password_configured: false,
  environment_credentials: false,
})
const execution = ref({ concurrency: 1, public_base_url: '' })
const visionLlm = ref<VisionLLMConfig>({
  enabled: false,
  base_url: '',
  model: 'gpt-4o-mini',
  timeout_seconds: 6,
  api_key_configured: false,
})
const visionApiKey = ref('')
const clearVisionKey = ref(false)
const capacity = ref<any>(null)
const password = ref('')
const busy = ref(false)

onMounted(async () => {
  try {
    ;[access.value, execution.value, capacity.value, visionLlm.value] = await Promise.all([
      api<typeof access.value>('/settings/access'),
      api<typeof execution.value>('/settings/execution'),
      api<any>('/system/resources'),
      api<VisionLLMConfig>('/settings/vision-llm'),
    ])
  } catch (e) {
    message.error((e as Error).message)
  }
})

async function saveAccess() {
  busy.value = true
  try {
    access.value = await api('/settings/access', 'PUT', {
      enabled: access.value.enabled,
      ...(password.value ? { password: password.value } : {}),
    })
    password.value = ''
    emit('saved')
    message.success('访问设置已生效')
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    busy.value = false
  }
}

async function saveExecution() {
  busy.value = true
  try {
    execution.value = await api('/settings/execution', 'PUT', execution.value)
    emit('saved')
    message.success('执行设置已保存')
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    busy.value = false
  }
}

async function saveVisionLlm() {
  busy.value = true
  try {
    visionLlm.value = await api<VisionLLMConfig>('/settings/vision-llm', 'PUT', {
      enabled: visionLlm.value.enabled,
      base_url: visionLlm.value.base_url,
      model: visionLlm.value.model,
      timeout_seconds: visionLlm.value.timeout_seconds,
      clear_api_key: clearVisionKey.value,
      ...(visionApiKey.value.trim() ? { api_key: visionApiKey.value.trim() } : {}),
    })
    visionApiKey.value = ''
    clearVisionKey.value = false
    message.success('视觉大模型设置已保存')
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <section v-if="props.section === 'all' || props.section === 'general'" class="panel settings-section">
    <div class="section-title"><h2>访问与分享</h2></div>
    <div class="setting-row"><div><b>总管理口令</b><p>开启后，总管理入口需要口令；账号分享链接仍可直接访问对应账号。</p></div><NSwitch v-model:value="access.enabled" :disabled="access.startup_override!==null" aria-label="总管理口令"/></div>
    <NAlert v-if="access.environment_credentials" type="info">管理口令或访问令牌由部署配置指定。请在 Compose 环境变量中修改。</NAlert>
    <NAlert v-else-if="access.startup_override!==null" type="info">访问开关由启动配置指定。</NAlert>
    <template v-if="!access.environment_credentials">
      <label>设置或修改口令<NInput v-model:value="password" type="password" show-password-on="click" autocomplete="new-password" placeholder="8–256 个字符，不修改时留空"/></label>
      <p class="helper">总入口免口令时，访问该地址即可管理全部账号。可在这里开启口令。</p>
      <NButton type="primary" :loading="busy" @click="saveAccess">保存访问设置</NButton>
    </template>
  </section>

  <section v-if="props.section === 'all' || props.section === 'general'" class="panel settings-section">
    <div class="section-title"><h2>执行资源</h2><span class="subtle">按账号分配独立会话</span></div>
    <div class="resource-summary" v-if="capacity"><span>{{capacity.cpu_count}} 个可用逻辑 CPU</span><span>{{capacity.memory_available_gib}} / {{capacity.memory_total_gib}} GiB 可用内存</span><strong>建议 {{capacity.recommended}} 路</strong></div>
    <div class="setting-row"><label>同时运行账号数<NInputNumber v-model:value="execution.concurrency" :min="1" :max="8"/></label><NButton v-if="capacity" @click="execution.concurrency=capacity.recommended">应用建议值</NButton></div>
    <p class="helper">{{capacity?.basis}}。同一账号始终互斥；降低并发不会中断已经开始的任务。</p>
    <label>外部访问地址<NInput v-model:value="execution.public_base_url" placeholder="https://你的域名（留空使用当前站点地址）"/></label>
    <NButton type="primary" :loading="busy" @click="saveExecution">保存执行设置</NButton>
  </section>

  <section v-if="props.section === 'all' || props.section === 'ai'" class="panel settings-section">
    <div class="section-title">
      <h2>呗果日常 · 视觉大模型（可选）</h2>
      <NTag size="small" :type="visionLlm.enabled?'success':'default'" :bordered="false">{{ visionLlm.enabled ? '已启用' : '使用内置语料库' }}</NTag>
    </div>
    <div class="setting-row">
      <div>
        <b>根据截图生成简短标题和正文</b>
        <p>开启后，发送 OpenAI 兼容多模态请求生成结构化短标题（≤ 10 字）与短正文（≤ 24 字）。模型不可用或超时时，自动降级从内置短语料库随机抽取。</p>
      </div>
      <NSwitch v-model:value="visionLlm.enabled" aria-label="启用呗果视觉大模型"/>
    </div>
    <div class="field-grid-two">
      <label>接口地址（Base URL）<NInput v-model:value="visionLlm.base_url" placeholder="例如 https://api.openai.com/v1"/></label>
      <label>模型名称<NInput v-model:value="visionLlm.model" placeholder="gpt-4o-mini"/></label>
    </div>
    <div class="field-grid-two">
      <label>
        API Key
        <small v-if="visionLlm.api_key_configured && !clearVisionKey" class="key-badge">已配置（留空保留原密钥）</small>
        <NInput v-model:value="visionApiKey" type="password" show-password-on="click" autocomplete="off" placeholder="留空表示不修改现有密钥"/>
      </label>
      <label>请求超时（秒）<NInputNumber v-model:value="visionLlm.timeout_seconds" :min="2" :max="20" :step="0.5"/></label>
    </div>
    <div class="llm-actions">
      <NButton type="primary" :loading="busy" @click="saveVisionLlm">保存视觉大模型设置</NButton>
      <NButton v-if="visionLlm.api_key_configured && !clearVisionKey" quaternary type="error" @click="clearVisionKey=true;visionApiKey=''">标记清除密钥</NButton>
      <NButton v-else-if="clearVisionKey" quaternary @click="clearVisionKey=false">撤销清除</NButton>
    </div>
  </section>
</template>
<style scoped>
.settings-section{margin-top:0}.setting-row{display:flex;align-items:center;justify-content:space-between;gap:20px;margin:16px 0}.setting-row p{font-size:12px;color:var(--muted);margin-top:6px;line-height:1.7}.settings-section label{display:block;font-size:13px;margin:14px 0;color:var(--text-secondary)}.settings-section label .n-input,.settings-section label .n-input-number{margin-top:8px}.resource-summary{display:flex;gap:16px;flex-wrap:wrap;color:var(--text-secondary);font-size:13px;padding:14px 16px;background:var(--surface-muted);border:1px solid var(--border);border-radius:8px}.resource-summary strong{color:var(--accent)}.field-grid-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}.key-badge{margin-left:8px;color:#10b981;font-weight:500}.llm-actions{display:flex;align-items:center;gap:12px;margin-top:12px}
</style>
