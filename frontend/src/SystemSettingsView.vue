<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton } from 'naive-ui'
import OnlineCatalogSettings from './OnlineCatalogSettings.vue'
import AdvancedSettings from './AdvancedSettings.vue'
import AccessSettings from './AccessSettings.vue'
import NotificationSettings from './NotificationSettings.vue'
import SystemPerformance from './SystemPerformance.vue'
import SystemUpdateSettings from './SystemUpdateSettings.vue'
import StorageManagement from './StorageManagement.vue'
import { commonTasks } from './taskOptions'
import type { Task, UpdateStatus } from './api'

type SectionId = 'online' | 'strategy' | 'modules' | 'general' | 'notifications' | 'storage_ai' | 'runtime'

const props = defineProps<{
  catalog: any
  diagnostics: any
  updateStatus?: UpdateStatus | null
  activeRunId?: string | null
  activeMetrics?: Record<string, any>
  tasks: Task[]
  busy: boolean
  shareMode?: boolean
}>()

const emit = defineEmits<{
  saved: []
  openTask: [taskId: string]
  updateStatus: [status: UpdateStatus]
  openUpdateModal: []
}>()

const section = ref<SectionId>(props.shareMode ? 'runtime' : window.location.hash==='#/system/strategy' ? 'strategy' : 'general')

const sections = computed<{ id: SectionId; label: string; hint: string }[]>(() => {
  if (props.shareMode) {
    return [{ id: 'runtime', label: '诊断工具', hint: '链路与输入探针' }]
  }
  return [
    { id: 'general', label: '常规与安全', hint: '口令、并发、域名与自动更新' },
    { id: 'online', label: '在线资源', hint: '角色策略、兑换码与推荐预设' },
    { id: 'strategy', label: '战斗与执行策略', hint: '任务超时、战斗与角色档案' },
    { id: 'modules', label: '模块高级参数', hint: '追猎、周本、驾驶与等待' },
    { id: 'notifications', label: '消息通知', hint: '全局渠道与推送测试' },
    { id: 'storage_ai', label: '存储与 AI', hint: '空间清理、录像与视觉模型' },
    { id: 'runtime', label: '环境与诊断', hint: '运行版本、性能与探针' },
  ]
})

const developerTasks = computed(() =>
  props.tasks.filter(t => !commonTasks(props.tasks).includes(t) && t.id !== 'login' && t.id !== 'routine_plan'),
)
</script>

<template>
  <div class="system-settings-shell">
    <nav class="settings-tabs" role="tablist" aria-label="系统设置分类">
      <button
        v-for="item in sections"
        :key="item.id"
        type="button"
        role="tab"
        class="settings-tab"
        :title="item.hint"
        :aria-selected="section === item.id"
        @click="section = item.id"
      >
        <strong>{{ item.label }}</strong>
        <small>{{ item.hint }}</small>
      </button>
    </nav>

    <div v-if="section === 'general' && !shareMode" class="settings-pane stack-col">
      <div class="settings-pane two-col">
        <AccessSettings section="general" @saved="emit('saved')" />
      </div>
      <SystemUpdateSettings
        :status="updateStatus"
        @updated="emit('updateStatus', $event)"
        @open-modal="emit('openUpdateModal')"
      />
    </div>

    <OnlineCatalogSettings v-if="section === 'online' && !shareMode" @saved="emit('saved')"/>
    <AdvancedSettings v-if="!shareMode && ['general','strategy','modules'].includes(section)" :section="section" :catalog="catalog" @saved="emit('saved')"/>
    <div v-else-if="section === 'notifications' && !shareMode" class="settings-pane single-col">
      <section class="panel">
        <div class="section-title">
          <h2>全局通知</h2>
          <span class="subtle">适用于所有选择「继承全局通知」的账号</span>
        </div>
        <p class="helper">读取到体力后，执行通知会附带本性像素余额与预计回满时间。</p>
        <NotificationSettings />
      </section>
    </div>

    <div v-else-if="section === 'storage_ai' && !shareMode" class="settings-pane stack-col">
      <StorageManagement />
      <div class="settings-pane two-col">
        <SystemPerformance mode="retention" settings />
        <AccessSettings section="ai" @saved="emit('saved')" />
      </div>
    </div>

    <div v-else-if="section === 'runtime'" class="settings-pane stack-col">
      <section v-if="!shareMode" class="panel">
        <div class="section-title"><h2>运行环境</h2></div>
        <div class="diagnostic-grid">
          <div><span>应用版本</span><b>{{ diagnostics?.version || '—' }}</b></div>
          <div><span>构建提交</span><b>{{ diagnostics?.build_sha || '—' }}</b></div>
          <div><span>浏览器版本</span><b>{{ diagnostics?.runtime?.chrome_version || '未安装' }}</b></div>
          <div><span>资源版本</span><b>{{ diagnostics?.runtime?.resource_version || '未安装' }}</b></div>
          <div><span>CPU OCR 模型</span><b>{{ diagnostics?.ocr_installed ? '已就绪' : '未安装' }}</b></div>
          <div v-if="diagnostics?.ocr_profile"><span>OCR 模式</span><b>{{ diagnostics.ocr_profile === 'low_cpu' ? '低占用' : '均衡' }}</b></div>
          <div v-if="diagnostics?.title_timeout_seconds">
            <span>标题 / 进场时限</span>
            <b>{{ diagnostics.title_timeout_seconds }} / {{ diagnostics.world_load_timeout_seconds }} 秒</b>
          </div>
          <div><span>执行模式</span><b>{{ diagnostics?.headless ? '无头浏览器' : '有头调试' }} / 并发 {{ diagnostics?.concurrency || 1 }}</b></div>
          <div><span>Python</span><b>{{ diagnostics?.python || '—' }}</b></div>
          <div><span>平台</span><b>{{ diagnostics?.platform || '—' }}</b></div>
        </div>
      </section>

      <SystemPerformance v-if="!shareMode" mode="monitor" :run-id="activeRunId" :metrics="activeMetrics" />

      <section class="panel">
        <details :open="shareMode">
          <summary class="dev-summary">开发与诊断工具</summary>
          <p class="helper" style="margin:8px 0 12px">链路探针用于验证浏览器、视频和输入。</p>
          <div class="dev-actions">
            <NButton v-for="item in developerTasks" :key="item.id" size="small" :disabled="busy" @click="emit('openTask', item.id)">
              {{ item.name }}
            </NButton>
          </div>
        </details>
      </section>
    </div>
  </div>
</template>

<style scoped>
.system-settings-shell {
  display: grid;
  gap: 18px;
}

.settings-tabs {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 8px;
  padding: 6px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  box-shadow: var(--shadow-card);
}

.settings-tab {
  display: grid;
  justify-items: start;
  gap: 2px;
  padding: 10px 14px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text-secondary);
  text-align: left;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.settings-tab strong {
  font-size: 14px;
  font-weight: 600;
}

.settings-tab small {
  font-size: 11.5px;
  color: var(--muted);
}

.settings-tab:hover:not([aria-selected='true']) {
  background: var(--surface-hover);
  color: var(--accent);
}

.settings-tab[aria-selected='true'] {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  color: var(--accent);
}

.settings-tab[aria-selected='true'] small {
  color: var(--accent);
  opacity: 0.85;
}

.settings-pane.two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
  align-items: start;
}

.settings-pane.single-col {
  max-width: 780px;
}

.settings-pane.stack-col {
  display: grid;
  gap: 18px;
}

.dev-summary {
  cursor: pointer;
  font-weight: 600;
  font-size: 14px;
}

.dev-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

@media (max-width: 1320px) {
  .settings-tabs { grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 4px; }
  .settings-tab { padding: 10px 6px; justify-items: center; }
  .settings-tab small { display: none; }
}

@media (max-width: 540px) {
  .settings-tabs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

@media (max-width: 960px) {
  .settings-pane.two-col {
    grid-template-columns: 1fr;
  }
}
</style>
