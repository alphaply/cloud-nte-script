<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { NButton, NInput, NSwitch, useMessage } from 'naive-ui'
import { api } from './api'

type Source = { label: string; url: string }
type Status = { version: string | null; synced_at: string | null; label?: string; profiles_count: number; codes_count: number; presets_count?: number; notices_count?: number }
type Settings = { sources: Source[]; presets: Source[]; auto_sync: boolean; proxy_enabled: boolean; proxy_url: string; status: Status }
type Probe = Source & Status & { ok: boolean; valid_codes_count?: number; latency_ms: number; error?: string }
const emit = defineEmits<{ saved: [] }>()
const path = '/settings/remote-catalog', message = useMessage()
const form = ref<Settings>(), probes = ref<Probe[]>([]), pending = ref(''), error = ref('')
async function load() {
  try { form.value = await api<Settings>(path) }
  catch (e) { error.value = (e as Error).message }
}
onMounted(load)
function move(index: number) {
  const rows = form.value!.sources
  rows.splice(index - 1, 0, ...rows.splice(index, 1))
  probes.value = []
}
async function execute(action: 'save' | 'sync' | 'probe') {
  if (!form.value || pending.value) return
  pending.value = action
  error.value = ''
  const { sources, proxy_enabled, proxy_url, auto_sync } = form.value
  const body = { sources, proxy_enabled, proxy_url, auto_sync }
  try {
    if (action === 'probe') {
      probes.value = await api<Probe[]>(path + '/probe?check_codes=true', 'POST', body)
      return
    }
    form.value = await api<Settings>(path, 'PUT', body)
    if (action === 'sync') {
      const result = await api<Status & { ok: boolean; error?: string; changes: { added: number; updated: number; removed: number } }>(path + '/sync', 'POST')
      if (!result.ok) throw new Error(`${result.error}。已保留原目录。`)
      form.value.status = result
      const { added, updated, removed } = result.changes
      message.success(`已同步 ${result.profiles_count} 位角色。兑换码新增 ${added} 条，更新 ${updated} 条，移除 ${removed} 条。`)
    } else message.success('已保存在线资源设置')
    emit('saved')
  } catch (e) { error.value = (e as Error).message }
  finally { pending.value = '' }
}
</script>
<template>
  <section class="panel online-catalog" aria-label="在线资源">
    <h3>角色策略、兑换码与推荐预设</h3>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="form">
      <p v-if="form.status.version" class="summary">
        本地版本 {{ form.status.version }} · {{ form.status.profiles_count }} 位角色 · {{ form.status.codes_count }} 条兑换码<br>
        {{ form.status.presets_count ? form.status.presets_count + ' 条预设数据' : '内置推荐预设' }} · {{ form.status.notices_count ?? 0 }} 条公告（首页只显示当前有效的公告）<br>
        上次同步：{{ new Date(form.status.synced_at!).toLocaleString() }} · {{ form.status.label }}
      </p>
      <p v-else class="summary">尚未同步，当前使用内置角色档案和推荐预设。同步只更新可选方案，保留已有排班。</p>
      <p class="helper">在「执行计划 → 每周排班 → 套用推荐预设」选择方案。同步不会改动已有排班。</p>
      <b>文档站来源</b>
      <p class="helper">填写站点根地址，不含 downloads/。同步按顺序尝试，某个来源不可用时自动尝试下一项。</p>
      <div v-for="(row, index) in form.sources" :key="index" class="source">
        <NInput v-model:value="row.label" placeholder="来源名称" :maxlength="80" :disabled="!!pending" @update:value="probes=[]"/>
        <NInput v-model:value="row.url" placeholder="https://…/" :disabled="!!pending" @update:value="probes=[]"/>
        <div class="actions">
          <NButton size="small" :disabled="index===0 || !!pending" @click="move(index)">上移</NButton>
          <NButton size="small" :disabled="form.sources.length===1 || !!pending" @click="form.sources.splice(index, 1); probes=[]">移除</NButton>
        </div>
      </div>
      <div class="actions">
        <NButton size="small" :disabled="form.sources.length>=8 || !!pending" @click="form.sources.push({label:'自定义源', url:''}); probes=[]">＋ 自定义源</NButton>
        <NButton v-for="item in form.presets" :key="item.url" size="small" quaternary :disabled="!!pending || form.sources.length>=8 || form.sources.some(s => s.url===item.url)" @click="form.sources.push({...item}); probes=[]">＋ {{ item.label }}</NButton>
      </div>
      <label><NSwitch v-model:value="form.proxy_enabled" :disabled="!!pending" @update:value="probes=[]"/>通过 HTTP(S) 代理同步</label>
      <NInput v-if="form.proxy_enabled" v-model:value="form.proxy_url" type="password" show-password-on="click" placeholder="http://代理主机:端口" :disabled="!!pending" @update:value="probes=[]"/>
      <label><NSwitch v-model:value="form.auto_sync" :disabled="!!pending"/>启动时检查，每日 05:15 自动同步（服务时区）</label>
      <div class="actions">
        <NButton :loading="pending==='probe'" :disabled="!!pending" @click="execute('probe')">检查连通性</NButton>
        <NButton :loading="pending==='save'" :disabled="!!pending" @click="execute('save')">保存设置</NButton>
        <NButton type="primary" :loading="pending==='sync'" :disabled="!!pending" @click="execute('sync')">保存并立即同步</NButton>
      </div>
      <div v-if="probes.length" class="probe-results">
        <table><thead><tr><th>来源</th><th>状态</th><th>延迟</th><th>远端版本</th><th>角色</th><th>有效码 / 总数</th></tr></thead>
          <tbody><tr v-for="(result, i) in probes" :key="i">
            <td>{{ result.label }}</td><td :class="result.ok ? 'ok' : 'failure'">● {{ result.ok ? '可用' : result.error }}</td>
            <td>{{ result.latency_ms }} ms</td><td>{{ result.version || '—' }}</td>
            <td>{{ result.ok ? result.profiles_count : '—' }}</td><td>{{ result.ok ? `${result.valid_codes_count} / ${result.codes_count}` : '—' }}</td>
          </tr></tbody>
        </table>
        <small>延迟按读取清单计时。有效码已排除过期条目，包含待核实的兑换码；账号领取记录另计。</small>
      </div>
    </template>
    <NButton v-else-if="error" @click="load">重新加载</NButton>
  </section>
</template>
<style scoped>
.online-catalog { display:grid; grid-template-columns:minmax(0,1fr); gap:14px; max-width:980px; }
h3,p { margin:0; overflow-wrap:anywhere; }
.summary { padding:14px; border-radius:10px; background:var(--surface-muted); line-height:1.8; }
.source { display:grid; grid-template-columns:minmax(130px,1fr) 3fr auto; gap:8px; align-items:center; }
.actions,label { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
.probe-results { overflow:auto; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:10px; border-bottom:1px solid var(--border); white-space:nowrap; }
small { color:var(--muted); display:block; margin-top:12px; }
.ok { color:var(--success, #158053); }
.failure,[role=alert] { color:var(--warning-text); }
@media(max-width:740px) { .source { grid-template-columns:minmax(0,1fr); padding-bottom:12px; border-bottom:1px solid var(--border); } }
</style>
