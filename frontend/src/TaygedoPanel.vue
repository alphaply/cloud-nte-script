<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  NButton, NCheckbox, NEmpty, NForm, NFormItem, NInput, NModal, NPopconfirm,
  NRadioButton, NRadioGroup, NSwitch, NTag, NTimePicker, useMessage,
} from 'naive-ui'
import {
  api, statusLabels, taygedoConfig, taygedoTasks, type TaygedoAccount, type TaygedoLog,
} from './api'

const base = '/taygedo/accounts'
const message = useMessage()
const rows = ref<TaygedoAccount[]>([])
const busy = ref(false)
const editor = ref(false)
const editing = ref('')
const form = ref(taygedoConfig())
const loginTarget = ref<TaygedoAccount>()
const mode = ref('password')
const phone = ref(''), password = ref(''), code = ref(''), remember = ref(true)
const history = ref<TaygedoAccount>()
// Keep the last rendered title through leave while clearing credentials immediately.
const loginTitle = computed<string>(last => loginTarget.value
  ? '塔吉多登录 · ' + loginTarget.value.name : last ?? '塔吉多登录')
const historyTitle = computed<string>(last => history.value
  ? '最近 30 条签到记录 · ' + history.value.name : last ?? '最近 30 条签到记录')
const logs = ref<TaygedoLog[]>([])
const authLabels = { ready: '凭证有效', required: '需重新登录', unknown: '未登录' }
const label = (status?: string) => status && statusLabels[status] || '待签到'
function tone(status?: string) {
  if (status === 'succeeded' || status === 'ready') return 'success'
  if (status === 'failed' || status === 'required') return 'error'
  if (status === 'partial') return 'warning'
  return 'default'
}
function clock(value: number | null) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', hour12: false, month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  }) : '—'
}
async function reload() {
  rows.value = await api<TaygedoAccount[]>(base)
}
async function action(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  try { await fn() }
  catch (error) { message.error(error instanceof Error ? error.message : '操作失败') }
  finally { busy.value = false }
}
let timer: number
onMounted(() => {
  void action(reload)
  timer = window.setInterval(() => {
    if (!document.hidden && !busy.value) void reload().catch(() => {})
  }, 30000)
})
onBeforeUnmount(() => window.clearInterval(timer))

function edit(row?: TaygedoAccount) {
  editing.value = row?.id || ''
  form.value = taygedoConfig(row)
  editor.value = true
}
function login(row?: TaygedoAccount) {
  mode.value = 'password'
  phone.value = password.value = code.value = ''
  remember.value = true
  loginTarget.value = row
}
function save() {
  void action(async () => {
    const id = editing.value
    const row = await api<TaygedoAccount>(id ? base + '/' + id : base, id ? 'PUT' : 'POST', form.value)
    editor.value = false
    if (!id) login(row)
    await reload()
  })
}
function authenticate(send = false) {
  void action(async () => {
    const path = base + '/' + loginTarget.value!.id + '/login/'
    if (send) {
      await api(path + 'sms/send', 'POST', { phone: phone.value })
      message.success('验证码已发送')
      return
    }
    if (mode.value === 'password') {
      await api(path + 'password', 'POST', { phone: phone.value, password: password.value, remember: remember.value })
    } else {
      await api(path + 'sms/verify', 'POST', { phone: phone.value, code: code.value })
    }
    login()
    message.success('登录成功')
    await reload()
  })
}
function run(row?: TaygedoAccount, force = false) {
  void action(async () => {
    const results = row
      ? [await api<TaygedoLog>(base + '/' + row.id + '/checkin', 'POST', { force })]
      : await api<TaygedoLog[]>('/taygedo/checkin-all', 'POST')
    const detail = results.some(r => r.status === 'failed' || r.status === 'partial' || r.error)
    const summary = row ? row.name + ' · ' + label(results[0].status)
      : '已完成 ' + results.filter(r => r.status === 'succeeded').length + ' / ' + results.length + ' 个，跳过 ' + results.filter(r => r.status === 'skipped').length + ' 个'
    if (detail) message.warning(summary + '，请查看签到记录')
    else message.info(summary)
    await reload()
  })
}
function records(row: TaygedoAccount) {
  void action(async () => {
    logs.value = await api<TaygedoLog[]>(base + '/' + row.id + '/logs')
    history.value = row
  })
}
function remove(row: TaygedoAccount) {
  void action(async () => {
    await api(base + '/' + row.id, 'DELETE')
    await reload()
  })
}
</script>

<template>
  <section class="taygedo panel">
    <div class="section-title">
      <h2>塔吉多自动签到 <span class="count">{{ rows.length }}</span></h2>
      <div class="buttons">
        <NButton secondary :disabled="busy || !rows.some(r => r.enabled)" @click="run()">一键全部签到</NButton>
        <NButton type="primary" :disabled="busy" @click="edit()">＋ 添加塔吉多账号</NButton>
      </div>
    </div>
    <p class="hint">塔吉多账号与游戏账号分开管理。仅签到《异环》，不占用云游戏时长。</p>
    <NEmpty v-if="!rows.length" description="添加塔吉多账号后，可设置每日自动签到时间" style="padding:32px 0"/>
    <div v-else class="account-grid">
      <article v-for="row in rows" :key="row.id" class="account-card">
        <div class="account-top">
          <div class="account-identity">
            <div class="avatar">{{ row.name.slice(0, 1) }}</div>
            <div><h3>{{ row.name }}</h3><div class="account-uid">{{ row.phone || '尚未登录' }}</div></div>
          </div>
          <NTag size="small" :type="tone(row.auth_status)">{{ authLabels[row.auth_status] }}</NTag>
        </div>
        <div v-if="row.note" class="account-uid">{{ row.note }}</div>
        <div class="account-top">
          <strong>今日签到</strong>
          <NTag size="small" :type="tone(row.today_status)">{{ label(row.today_status) }}</NTag>
        </div>
        <div class="badges">
          <NTag v-for="(name, key) in taygedoTasks" :key="key" size="small" :bordered="false"
            :title="row.today[key]?.message" :type="tone(row.today[key]?.status)">
            {{ name }} · {{ row.tasks[key] ? label(row.today[key]?.status) : '已关闭' }}
          </NTag>
        </div>
        <div class="account-uid">最近签到 {{ clock(row.last_run_at) }} <span v-if="row.last_status">· {{ label(row.last_status) }}</span><br>
          下次自动签到 {{ row.enabled ? clock(row.next_run_at) : '已关闭' }}（北京时间）</div>
        <div class="buttons">
          <NButton type="primary" size="small" :disabled="busy || row.auth_status === 'unknown'" @click="run(row)">立即签到</NButton>
          <NButton size="small" :disabled="busy" @click="records(row)">签到记录</NButton>
          <NPopconfirm @positive-click="run(row, true)">
            <template #trigger><NButton text size="small" :disabled="busy || !row.phone">强制重跑</NButton></template>
            重新检查所有已启用项目，包括今日已完成项？
          </NPopconfirm>
        </div>
        <div class="buttons">
          <NButton text type="primary" :disabled="busy" @click="edit(row)">编辑</NButton>
          <NButton text type="primary" :disabled="busy" @click="login(row)">{{ row.phone ? '重新登录' : '登录' }}</NButton>
          <NPopconfirm @positive-click="remove(row)">
            <template #trigger><NButton text type="error" :disabled="busy">删除</NButton></template>
            删除「{{ row.name }}」及其凭据和全部签到记录？
          </NPopconfirm>
        </div>
      </article>
    </div>

    <NModal v-model:show="editor" preset="card" class="account-notice-modal"
      :title="editing ? '编辑塔吉多账号' : '添加塔吉多账号'">
      <NForm @submit.prevent="save">
        <NFormItem label="名称"><NInput v-model:value="form.name" maxlength="80" placeholder="账号名称"/></NFormItem>
        <NFormItem label="备注"><NInput v-model:value="form.note" maxlength="200" placeholder="选填"/></NFormItem>
        <NFormItem label="每日任务">
          <div class="buttons">
            <NCheckbox v-for="(name,key) in taygedoTasks" :key="key" v-model:checked="form.tasks[key]">{{ name }}</NCheckbox>
          </div>
        </NFormItem>
        <p class="account-uid">金币任务会浏览、点赞并分享异环社区帖子。关闭自动签到后，一键全部签到也会跳过该账号。</p>
        <NFormItem label="每日自动签到（北京时间）">
          <div class="buttons"><NSwitch v-model:value="form.enabled"/>
            <NTimePicker v-model:formatted-value="form.daily_time" format="HH:mm" value-format="HH:mm" :clearable="false" :disabled="!form.enabled"/>
          </div>
        </NFormItem>
        <NButton type="primary" attr-type="submit" :loading="busy" :disabled="!form.name.trim()">{{ editing ? '保存' : '保存并登录' }}</NButton>
      </NForm>
    </NModal>

    <NModal :show="!!loginTarget" preset="card" class="account-notice-modal" :closable="!busy" :mask-closable="!busy"
      :title="loginTitle" @update:show="v => { if (!v) login() }">
      <NForm @submit.prevent="authenticate()">
        <NRadioGroup v-model:value="mode">
          <NRadioButton value="password">密码登录</NRadioButton><NRadioButton value="sms">短信验证码登录</NRadioButton>
        </NRadioGroup>
        <NFormItem label="手机号" style="margin-top:18px">
          <NInput v-model:value="phone" maxlength="11" :placeholder="loginTarget?.phone || '请输入手机号'"/>
        </NFormItem>
        <template v-if="mode === 'password'">
          <NFormItem label="密码"><NInput v-model:value="password" type="password" placeholder="请输入密码"/></NFormItem>
          <NCheckbox v-model:checked="remember">在本地加密保存密码，凭证过期时自动重登</NCheckbox>
        </template>
        <NFormItem v-else label="短信验证码">
          <NInput v-model:value="code" maxlength="8" placeholder="验证码"/>
          <NButton :disabled="busy || phone.length !== 11" @click="authenticate(true)">发送验证码</NButton>
        </NFormItem>
        <NButton block style="margin-top:20px" type="primary" attr-type="submit" :loading="busy"
          :disabled="phone.length !== 11 || !(mode === 'password' ? password : code)">登录</NButton>
      </NForm>
    </NModal>

    <NModal :show="!!history" preset="card" class="account-notice-modal" :title="historyTitle"
      @update:show="v => { if (!v) history = undefined }">
      <NEmpty v-if="!logs.length" description="暂无签到记录"/>
      <div v-for="log in logs" :key="log.id" class="record">
        <div class="account-top">
          <strong>{{ clock(log.started_at) }} · {{ log.source === 'manual' ? '手动' : '定时' }}</strong>
          <NTag size="small" :type="tone(log.status)">{{ label(log.status) }}</NTag>
        </div>
        <template v-for="(name,key) in taygedoTasks" :key="key">
          <div v-if="log.details[key]">{{ name }} · {{ label(log.details[key]?.status) }} · {{ log.details[key]?.message }}</div>
        </template>
      </div>
    </NModal>
  </section>
</template>

<style scoped>
.taygedo .section-title { flex-wrap: wrap; gap: 12px; }
.hint { margin: 0 0 16px; color: var(--text-secondary); line-height: 1.6; }
.buttons, .badges { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.badges { gap: 6px; }
.record { padding: 14px 0; border-bottom: 1px solid var(--border); line-height: 2; }
</style>
