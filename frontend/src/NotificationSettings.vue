<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NAlert, NButton, NCheckbox, NCheckboxGroup, NInput, NSelect, useMessage } from 'naive-ui'
import { api, shareId, statusLabels } from './api'
import type { components } from './generated/api'

type Options = components['schemas']['NotificationView']
type Secret = 'serverchan_key' | 'pushplus_token' | 'webhook_url' | 'webhook_headers' | 'webhook_body'
type Receipt = { channel: keyof typeof channelNames; ok: boolean; message: string }
const props = defineProps<{ accountId?: string; accountName?: string }>()
const channelNames = { serverchan: 'Server 酱', pushplus: 'PushPlus', webhook: '自定义 Webhook' }
const statuses = ['succeeded', 'partial', 'failed', 'waiting_login', 'interrupted', 'cancelled', 'skipped']
const emptySecrets = (): Record<Secret, string> => ({ serverchan_key: '', pushplus_token: '', webhook_url: '', webhook_headers: '', webhook_body: '' })
const path = computed(() => props.accountId ? '/accounts/' + props.accountId + '/notifications' : '/settings/notifications')
const modes = computed(() => [
  ...(props.accountId ? [{ label: '继承全局通知', value: 'inherit' }] : []),
  { label: props.accountId ? '单独设置' : '启用全局通知', value: 'custom' },
  { label: '关闭通知', value: 'off' },
])
const settings = ref<Options>()
const secrets = ref(emptySecrets())
const cleared = ref<Secret[]>([])
const original = ref('')
const message = useMessage()
const busy = ref(false), error = ref('')
const receipts = ref<Receipt[]>([])
const dirty = computed(() => JSON.stringify(settings.value) !== original.value || cleared.value.length > 0 || Object.values(secrets.value).some(Boolean))

function accept(value: Options) {
  settings.value = value
  original.value = JSON.stringify(value)
  secrets.value = emptySecrets()
  cleared.value = []
}
async function load() {
  error.value = ''
  try { accept(await api<Options>(path.value)) }
  catch (e) { error.value = (e as Error).message }
}
onMounted(load)

const secretFields: { key: Secret; label: string; hint: string; area?: boolean }[] = [
  { key: 'serverchan_key', label: 'SendKey', hint: 'SCT 或 sctp 开头' },
  { key: 'pushplus_token', label: 'PushPlus Token', hint: '填写用户令牌或消息令牌' },
  { key: 'webhook_url', label: 'Webhook 地址', hint: 'https://…' },
  { key: 'webhook_headers', label: '请求头（可选）', hint: '{"Authorization":"Bearer …"}', area: true },
  { key: 'webhook_body', label: '请求体模板（可选）', hint: '{"text":"{{content}}"}', area: true },
]
function fieldsFor(channel: string) {
  return secretFields.filter(f => f.key.startsWith(channel + '_'))
}
function toggleClear(key: Secret) {
  secrets.value[key] = ''
  cleared.value = cleared.value.includes(key) ? cleared.value.filter(k => k !== key) : [...cleared.value, key]
}
async function save() {
  if (!settings.value) return
  busy.value = true; error.value = ''; receipts.value = []
  try {
    const { mode, channels, events, webhook_method, webhook_format } = settings.value
    const replacements = Object.fromEntries(Object.entries(secrets.value).filter(([key, val]) => val.trim() || cleared.value.includes(key as Secret)))
    accept(await api<Options>(path.value, 'PUT', { mode, channels, events, webhook_method, webhook_format, ...replacements }))
    message.success(props.accountId ? '已保存此账号的通知设置' : '已保存全局通知设置')
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
async function sendTest() {
  busy.value = true; error.value = ''; receipts.value = []
  try { receipts.value = await api<Receipt[]>(path.value + '/test', 'POST') }
  catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>

<template>
  <div class="notification-settings">
    <NAlert v-if="error" type="error" role="alert">{{ error }}</NAlert>
    <NButton v-if="!settings && error" @click="load">重新加载</NButton>
    <p v-else-if="!settings" role="status">正在读取通知设置…</p>
    <template v-if="settings">
      <label>{{ accountName || '所有继承全局设置的账号' }}
        <NSelect v-model:value="settings.mode" aria-label="通知方式" :options="modes" :disabled="busy"/>
      </label>
      <p v-if="settings.mode === 'inherit'" class="helper">
        {{ settings.global_channels.length ? '当前全局渠道 · ' + settings.global_channels.map(ch => channelNames[ch]).join('、') : '全局通知当前已关闭' }}
      </p>
      <template v-if="settings.mode === 'custom'">
        <fieldset><legend>任务结束时通知</legend>
          <NCheckboxGroup v-model:value="settings.events" class="notice-checks" :disabled="busy">
            <NCheckbox v-for="s in statuses" :key="s" :value="s">{{ statusLabels[s] }}</NCheckbox>
          </NCheckboxGroup>
        </fieldset>
        <fieldset><legend>接收渠道</legend>
          <NCheckboxGroup v-model:value="settings.channels" class="notice-checks" :disabled="busy">
            <NCheckbox v-for="(name, key) in channelNames" :key="key" :value="key">{{ name }}</NCheckbox>
          </NCheckboxGroup>
        </fieldset>
        <div v-for="channel in settings.channels" :key="channel" class="notice-channel">
          <strong>{{ channelNames[channel] }}</strong>
          <p v-if="channel === 'pushplus'" class="helper">自动发送 HTML 报告，先列出需要关注的模块，再展示完成与跳过的项目。</p>
          <div v-if="channel === 'webhook'" class="notice-method">
            <label>请求方式<NSelect v-model:value="settings.webhook_method" aria-label="请求方式" :options="['POST','PUT','PATCH'].map(value => ({value, label:value}))"/></label>
            <label>请求体格式<NSelect v-model:value="settings.webhook_format" aria-label="请求体格式" :options="[{value:'json',label:'JSON'},{value:'text',label:'纯文本'}]"/></label>
          </div>
          <div v-for="f in fieldsFor(channel)" :key="f.key" class="notice-field">
            <label :for="'notice-' + f.key">{{ f.label }} <small v-if="settings.configured[f.key]">{{ cleared.includes(f.key) ? '保存后清除' : '已配置' }}</small></label>
            <NInput v-model:value="secrets[f.key]" :type="f.area ? 'textarea' : 'password'"
              :input-props="{ id: 'notice-' + f.key, 'aria-label': f.label, autocomplete: 'off' }"
              :disabled="busy || cleared.includes(f.key)" :rows="2" show-password-on="click"
              :placeholder="settings.configured[f.key] ? '留空保留已保存内容' : f.key === 'webhook_body' && settings.webhook_format === 'text' ? '{{content}}' : f.hint"/>
            <NButton v-if="settings.configured[f.key]" text size="tiny" :disabled="busy" @click="toggleClear(f.key)">{{ cleared.includes(f.key) ? '撤销清除' : '清除此项' }}</NButton>
          </div>
          <details v-if="channel === 'webhook'" class="helper">
            <summary>任务报告与模板变量</summary>
            <p>默认 JSON 的 <code>report</code> 包含账号余额、畅玩卡状态、任务起止时间和逐项回执。免费与付费时长以分钟计。</p>
            <p>纯文本用 <code v-pre>{{content}}</code>，接收端支持 HTML 时可使用 <code v-pre>{{html}}</code>。</p>
            <p>完整报告 <code v-pre>{{report}}</code>，逐项结果 <code v-pre>{{steps}}</code>，余额与采集时间 <code v-pre>{{balance}}</code>。在 JSON 中把变量作为完整的字符串值，可以保留对象、数组和数字类型。</p>
            <code v-pre>{{title}} {{content}} {{account}} {{task}} {{status}} {{run_id}} {{started_at}} {{finished_at}} {{elapsed_seconds}} {{free_minutes}} {{paid_minutes}} {{membership_status}} {{membership_days}} {{membership_expires_at}}</code>
            <p>更换地址时请重新填写所需的请求头和模板。</p>
          </details>
        </div>
      </template>
      <div class="notice-actions">
        <NButton type="primary" :disabled="!dirty" :loading="busy" @click="save">{{ accountId ? '保存此账号通知' : '保存全局通知' }}</NButton>
        <NButton v-if="settings.mode === 'custom' || (settings.mode === 'inherit' && !shareId && settings.global_channels.length)" :disabled="!!dirty || busy" @click="sendTest">发送测试通知</NButton>
      </div>
      <NAlert v-for="receipt in receipts" :key="receipt.channel" :type="receipt.ok ? 'success' : 'error'">{{ channelNames[receipt.channel] }} · {{ receipt.message }}</NAlert>
    </template>
  </div>
</template>

<style scoped>
.notification-settings, .notice-channel { display: grid; gap: 14px; min-width: 0; }
.notification-settings label { display: grid; gap: 5px; font-size: 13px; color: var(--text-secondary); }
.notice-field { display: grid; gap: 5px; }
.notice-field label { display: block; }
.notice-field .n-button { justify-self: start; }
fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
legend { font-size: 13px; font-weight: 600; margin-bottom: 7px; }
.notice-checks, .notice-actions { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.notice-channel { padding: 14px; border-radius: 10px; background: var(--surface-muted); border: 1px solid var(--border); }
.notice-method { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.notice-channel small { color: var(--muted); }
.notice-channel code { overflow-wrap: anywhere; }
</style>
