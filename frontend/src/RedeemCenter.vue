<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NEmpty, NModal, NSelect, NTag, useDialog, useMessage } from 'naive-ui'
import { api, statusLabels, timeLabel, type Account, type Run } from './api'

const labels = { unredeemed: '未兑换', redeemed: '已兑换', already_used: '已用过', expired: '已过期', failed: '待核对', ignored: '已忽略' }
type Code = {
  region: string; code: string; event: string; rewards: string; expires_at: string | null
  status: keyof typeof labels; remote_status: string; game_feedback: string; last_attempt_at: number | null
  source: string; redeemable: boolean
}
type Ledger = { codes: Code[]; redeemable_count: number }
const props = defineProps<{ account: Account; activeRunId?: string }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const path = `/accounts/${props.account.id}/redeem-codes`, message = useMessage(), dialog = useDialog()
const ledger = ref<Ledger>(), region = ref(''), status = ref(''), busy = ref(false), error = ref('')
const pendingCount = computed(() => ledger.value?.codes.filter(row =>
  row.region === '国服' && row.status === 'unredeemed' && row.redeemable).length ?? 0)
const statuses = [{ label: '全部状态', value: '' }, { label: '可兑换', value: 'available' },
  ...Object.entries(labels).map(([value, label]) => ({ label, value }))]
const regions = [{ label: '全部区服', value: '' }, ...['国服','国际服'].map(value => ({ label: value, value }))]
const list = computed(() => (ledger.value?.codes || []).filter(row =>
  (!region.value || row.region === region.value) &&
  (!status.value || row.status === status.value || (status.value === 'available' && row.redeemable))))
async function refresh(sync = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (sync) {
      const result = await api<{ok:boolean; error?:string}>(path + '/sync', 'POST')
      if (!result.ok) throw new Error(`${result.error}。原目录已保留。`)
      emit('changed')
    }
    ledger.value = await api<Ledger>(path)
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
onMounted(() => refresh())
watch([() => props.account, () => props.activeRunId], ([account, run], [, previousRun]) => {
  // A result awaiting review changes the row without changing the total.
  if (account.redeemable_count !== ledger.value?.redeemable_count || (previousRun && previousRun !== run)) void refresh()
})
let closed = false
onUnmounted(() => { closed = true })
function confirmRun() {
  if (busy.value || !pendingCount.value) return
  dialog.warning({
    title: '一键去游戏领取',
    content: `将为「${props.account.name}」启动一次云游戏任务并占用云时长。仅提交未兑换、未过期的国服码（当前共 ${pendingCount.value} 条），待核对项不会重试。奖励请到游戏邮箱查收。`,
    positiveText: '启动领取', negativeText: '取消',
    onPositiveClick: async () => {
      if (busy.value || closed) return
      busy.value = true
      try {
        const run = await api<Run>(path + '/run', 'POST')
        if (closed) return
        message.success(`兑换任务${statusLabels[run.status] || run.status}，正在打开运行监控。`)
        emit('changed')
        emit('close')
        window.location.hash = '/runs/' + run.id
      } catch (e) { message.error((e as Error).message) }
      finally { busy.value = false }
    },
  })
}
async function mark(item: Code, status: 'redeemed' | 'ignored' | 'unredeemed') {
  if (busy.value) return
  busy.value = true
  try {
    ledger.value = await api<Ledger>(path + '/mark', 'POST', { code: item.code, region: item.region, status })
    emit('changed')
  } catch (e) { message.error((e as Error).message) }
  finally { busy.value = false }
}
async function copy(code: string) {
  try { await navigator.clipboard.writeText(code); message.success('已复制兑换码') }
  catch { message.warning('无法访问剪贴板，请选中兑换码手动复制') }
}
</script>
<template>
  <NModal :show="true" preset="card" :title="`兑换码中心 · ${account.name}`" style="width:min(760px,94vw)" :content-style="{maxHeight:'76dvh',overflowY:'auto'}" @update:show="show => !show && emit('close')">
    <div class="tools">
      <strong>可兑换 {{ ledger?.redeemable_count ?? '—' }} 条</strong>
      <NSelect v-model:value="region" :options="regions" aria-label="区服筛选"/>
      <NSelect v-model:value="status" :options="statuses" aria-label="状态筛选"/>
      <NButton :loading="busy" @click="refresh(true)">同步最新兑换码</NButton>
      <NButton type="primary" :disabled="busy || !pendingCount || !account.enabled" @click="confirmRun">一键去游戏领取</NButton>
    </div>
    <p class="helper">自动领取仅提交未兑换的国服码（{{ pendingCount }} 条），不受筛选影响。待核对项请先检查游戏邮件，再按需恢复未领。复制后也可手动兑换；标记只影响此账号的本地记录。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <NEmpty v-if="!busy && !list.length" :description="ledger?.codes.length ? '没有符合筛选条件的兑换码' : '暂无兑换码，请先同步目录'"/>
    <article v-for="row in list" :key="row.region+':'+row.code">
      <div class="tools">
        <NTag size="small" :bordered="false">{{ row.region }}</NTag>
        <code>{{ row.code }}</code><NButton text type="primary" @click="copy(row.code)">复制</NButton>
        <NTag size="small" :type="row.redeemable ? 'success' : 'default'">{{ labels[row.status] }}</NTag>
      </div>
      <p>{{ row.event }} · {{ row.rewards }}</p>
      <small>{{ row.expires_at ? '截止 '+new Date(row.expires_at).toLocaleString() : '截止时间未知' }}{{ row.remote_status==='unconfirmed'?' · 待核实':'' }}{{ row.source==='manual_mark'?' · 手动标记':'' }}</small>
      <p v-if="row.game_feedback">上次反馈（{{ timeLabel(row.last_attempt_at) }}）：{{ row.game_feedback }}</p>
      <div class="tools marks">
        <NButton v-if="row.redeemable" size="small" secondary type="primary" :disabled="busy" @click="mark(row, 'redeemed')">标记已领</NButton>
        <NButton v-if="row.redeemable" size="small" quaternary :disabled="busy" @click="mark(row, 'ignored')">忽略</NButton>
        <NButton v-if="!['expired','unredeemed'].includes(row.status)" size="small" :disabled="busy" @click="mark(row, 'unredeemed')">恢复未领</NButton>
      </div>
    </article>
  </NModal>
</template>
<style scoped>
.tools { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.tools .n-select { width:128px; }
.tools strong { margin-right:auto; }
article { border-top:1px solid var(--border); padding:15px 0; overflow-wrap:anywhere; }
article p { margin:8px 0; white-space:pre-line; }
.marks { margin-top:10px; }
code { font-size:16px; user-select:all; font-weight:bold; }
small { color:var(--muted); }
[role=alert] { color:var(--warning-text); }
</style>
