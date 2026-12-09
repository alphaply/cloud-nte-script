<script setup lang="ts">
import { onBeforeUnmount,ref,watch } from 'vue'
import { NButton,NCheckbox,NInputNumber,useMessage } from 'naive-ui'
import { api } from './api'
import type { components } from './generated/api'
const props = withDefaults(
  defineProps<{ runId?: string | null; metrics?: Record<string, any>; settings?: boolean; mode?: 'all' | 'monitor' | 'retention' }>(),
  { mode: 'all' },
)
type Sample={at:number;[key:string]:number}
const samples=ref<Sample[]>([]), loading=ref(false), message=useMessage()
const preferences = ref<components['schemas']['DiagnosticPreferences']>()
const preferenceError = ref('')
const fields=[{key:'tree_cpu_percent',name:'CPU 使用',unit:'%（单核计 100%）'},{key:'tree_rss_mb',name:'运行内存',unit:'MB'},{key:'screenshot_ms',name:'取帧耗时',unit:'ms'},{key:'ocr_ms',name:'文字识别耗时',unit:'ms'}]
let version=0
async function load(){const id=props.runId, request=++version;if(!id){samples.value=[];return}try{const data=await api<Sample[]>(`/runs/${id}/metrics`);if(request===version)samples.value=data}catch{}}
watch(()=>props.runId,()=>void load(),{immediate:true})
async function loadPreferences() {
  preferenceError.value = ''
  try { preferences.value = await api('/settings/diagnostics') }
  catch (e) { preferenceError.value = (e as Error).message }
}
if (props.settings || props.mode === 'retention') void loadPreferences()
const timer = props.mode === 'retention' ? undefined : setInterval(() => void load(), 5000)
onBeforeUnmount(() => { version++; if (timer) clearInterval(timer) })
function values(key:string){return samples.value.map(s=>s[key]).filter((n):n is number=>Number.isFinite(n))}
function current(key:string){const v=props.metrics?.[key]??values(key).at(-1);return Number.isFinite(v)?Math.round(v*10)/10:'—'}
function average(key:string){const v=values(key);return v.length?Math.round(v.reduce((a,b)=>a+b,0)/v.length*10)/10:'—'}
function points(key:string){const vals=values(key), max=Math.max(...vals,1);return vals.map((n,i)=>`${(i/Math.max(1,vals.length-1))*280},${70-(n/max)*60}`).join(' ')}
async function save() {
  if (!preferences.value?.retention_days || !preferences.value.recording_retention_days || !preferences.value.result_retention_days) return
  loading.value = true
  try {
    preferences.value = await api('/settings/diagnostics', 'PUT', preferences.value)
    message.success('保存选项已应用于新建任务，保留期已更新')
  } catch (e) { message.error((e as Error).message) }
  finally { loading.value = false }
}
</script>
<template>
  <section v-if="mode === 'all' || mode === 'monitor'" class="performance-panel panel"><div class="section-title"><h2>性能监控</h2><span class="subtle">{{runId?'执行期间采样':'当前空闲'}}</span></div><div class="performance-grid"><article v-for="field in fields" :key="field.key" class="metric-card"><span>{{field.name}}</span><strong>{{current(field.key)}} <small>{{field.unit}}</small></strong><svg v-if="values(field.key).length>1" viewBox="0 0 280 80" role="img" :aria-label="`${field.name}变化曲线`"><path d="M0 20H280 M0 45H280 M0 70H280" stroke="#e3eaf3" stroke-dasharray="3 4"/><polyline :points="points(field.key)" fill="none" stroke="#648dbe" stroke-width="2.5" stroke-linejoin="round"/></svg><div v-else class="metric-empty">{{runId?'等待更多采样':'任务运行后显示曲线'}}</div><footer><span>平均 {{average(field.key)}}</span><span>峰值 {{values(field.key).length?Math.round(Math.max(...values(field.key))*10)/10:'—'}}</span></footer></article></div></section>
  <section v-if="(settings && mode === 'all') || mode === 'retention'" class="panel diagnostic-preferences">
    <h2>记录保留与诊断文件</h2>
    <div v-if="preferenceError" role="alert">{{ preferenceError }} <NButton text @click="loadPreferences">重新加载</NButton></div>
    <p v-else-if="!preferences" role="status">正在读取设置…</p>
    <template v-else>
      <div class="preference-row">
        <NCheckbox v-model:checked="preferences.save_recordings">保存游戏录像</NCheckbox>
        <p>进入游戏后录制画面。任务结束后可在「录像与导出」下载 WebM。</p>
      </div>
      <div class="preference-row">
        <NCheckbox v-model:checked="preferences.save_logs">保存诊断日志</NCheckbox>
        <p>保留执行过程并支持导出 JSONL。资源与领奖回执单独保存。</p>
      </div>
      <div class="preference-row">
        <NCheckbox v-model:checked="preferences.verbose_logs" :disabled="!preferences.save_logs">记录详细战斗日志</NCheckbox>
        <p>保存额外的战斗事件，便于排查输入和识别问题。</p>
      </div>
      <div class="preference-row"><NCheckbox v-model:checked="preferences.screenshots">调试模式：保留过程截图</NCheckbox><p>默认保留关键结果和报错现场。开启后额外保存巡场路点、站位和停车复核画面。</p></div>
      <div class="preference-row"><NCheckbox v-model:checked="preferences.performance_history">保存性能曲线</NCheckbox></div>
      <div class="retention-fields">
        <label>执行结果保留天数<NInputNumber v-model:value="preferences.result_retention_days" :min="1" :max="365"/></label>
        <label>详细日志和截图保留天数<NInputNumber v-model:value="preferences.retention_days" :min="1" :max="90"/></label>
        <label>自动录像保留天数<NInputNumber v-model:value="preferences.recording_retention_days" :min="1" :max="90"/></label>
      </div>
      <p class="helper">从任务结束起计算。默认保留 30 天执行结果、3 天详细日志和 3 天自动录像。调整也会影响已有记录。</p>
      <NButton type="primary" :disabled="!preferences.retention_days || !preferences.recording_retention_days || !preferences.result_retention_days" :loading="loading" @click="save">保存全局设置</NButton>
    </template>
  </section>
</template>
<style scoped>
.retention-fields{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}
.retention-fields label{font-size:12px;color:var(--text-secondary);width:165px}
.retention-fields :deep(.n-input-number){margin-top:6px}
</style>
<style scoped>.performance-panel{margin-top:0}.performance-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.metric-card{border:1px solid var(--border);border-radius:10px;padding:18px;background:var(--surface-muted)}.metric-card>span{font-size:12px;color:var(--muted)}.metric-card strong{font-size:27px;display:block;color:var(--text);margin:12px 0 4px;font-variant-numeric:tabular-nums}.metric-card strong small{font-size:11px;font-weight:400;color:var(--muted)}.metric-card svg{display:block;width:100%;height:95px}.metric-card svg path{stroke:var(--border-strong)}.metric-card svg polyline{stroke:var(--accent)}.metric-card footer{display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin:10px 0 0}.metric-empty{height:95px;display:grid;place-items:center;color:var(--muted);font-size:12px}.diagnostic-preferences{margin-top:0}.diagnostic-preferences h2{font-size:15px;margin-bottom:20px;color:var(--text)}.preference-row{border-bottom:1px solid var(--border);padding:14px 0}.preference-row p{font-size:12px;margin:6px 0 0 24px;color:var(--muted)}.diagnostic-preferences>label{display:block;font-size:12px;margin:20px 0;color:var(--text-secondary)}.diagnostic-preferences>.n-button{margin-top:6px}@media(max-width:650px){.performance-grid{grid-template-columns:1fr}}</style>
