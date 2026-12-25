<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NInput, NSwitch, NTag, useMessage } from 'naive-ui'
import { api, timeLabel, type UpdateStatus } from './api'
import { installModeLabels } from './updateUtils'

const props = defineProps<{
  status?: UpdateStatus | null
}>()

const emit = defineEmits<{
  updated: [status: UpdateStatus]
  openModal: []
}>()

const message = useMessage()
const localStatus = ref<UpdateStatus | null>(props.status ?? null)
const autoUpdateOnStart = ref(true)
const updateMirrorUrl = ref('')
const docsManifestUrl = ref('')
const saving = ref(false)
const checking = ref(false)

function syncFromStatus(next: UpdateStatus | null) {
  if (!next) return
  localStatus.value = next
  autoUpdateOnStart.value = next.auto_update_on_start
  updateMirrorUrl.value = next.update_mirror_url
  docsManifestUrl.value = next.docs_manifest_url
}

watch(() => props.status, value => {
  if (value) syncFromStatus(value)
})

async function load() {
  try {
    const next = await api<UpdateStatus>('/system/update')
    syncFromStatus(next)
    emit('updated', next)
  } catch (e) {
    message.error((e as Error).message)
  }
}

onMounted(() => {
  if (props.status) syncFromStatus(props.status)
  else void load()
})

async function saveSettings() {
  saving.value = true
  try {
    const next = await api<UpdateStatus>('/system/update/settings', 'POST', {
      auto_update_on_start: autoUpdateOnStart.value,
      update_mirror_url: updateMirrorUrl.value.trim(),
      docs_manifest_url: docsManifestUrl.value.trim(),
    })
    syncFromStatus(next)
    emit('updated', next)
    message.success('自动更新设置已保存')
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    saving.value = false
  }
}

async function checkNow() {
  checking.value = true
  try {
    const next = await api<UpdateStatus>('/system/update/check', 'POST')
    syncFromStatus(next)
    emit('updated', next)
    if (next.last_check_error && !next.has_update) {
      message.warning(next.last_check_error)
    } else if (next.has_update && next.latest_version) {
      message.success(`发现新版本 v${next.latest_version}`)
    } else {
      message.success(`当前已是最新版本 v${next.current_version}`)
    }
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <section class="panel update-settings" aria-label="自动更新">
    <div class="section-title">
      <h2>自动更新</h2>
      <div v-if="localStatus" class="status-tags">
        <NTag size="small" :bordered="false" type="info">{{ installModeLabels[localStatus.mode] }}</NTag>
        <NTag v-if="localStatus.has_update && localStatus.latest_version" size="small" :bordered="false" type="warning">
          可更新至 v{{ localStatus.latest_version }}
        </NTag>
        <NTag v-else size="small" :bordered="false" type="success">
          v{{ localStatus.current_version }}
        </NTag>
      </div>
    </div>

    <div v-if="localStatus" class="summary-bar">
      <span>当前版本：<b>v{{ localStatus.current_version }}</b></span>
      <span>最新版本：<b>{{ localStatus.latest_version ? `v${localStatus.latest_version}` : '尚未检查' }}</b></span>
      <span>上次检查：<b>{{ timeLabel(localStatus.last_checked_at) }}</b></span>
      <span v-if="localStatus.last_mirror_used">最近通道：<b>{{ localStatus.last_mirror_used }}</b></span>
    </div>

    <NAlert v-if="localStatus?.env_auto_update_override !== null && localStatus?.env_auto_update_override !== undefined" type="info">
      当前启动环境变量 <code>CLOUD_NTE_AUTO_UPDATE</code> 已强制设为
      <b>{{ localStatus.env_auto_update_override ? '开启' : '关闭' }}</b>，优先级高于此处开关。
    </NAlert>

    <NAlert v-if="localStatus?.last_rollback" type="warning">
      最近一次更新（v{{ localStatus.last_rollback.from_version }} → v{{ localStatus.last_rollback.to_version }}）已自动回滚：
      {{ localStatus.last_rollback.reason }}
    </NAlert>

    <NAlert v-if="localStatus?.cannot_apply_reason && localStatus.mode !== 'docker'" type="info">
      {{ localStatus.cannot_apply_reason }}
    </NAlert>

    <div class="setting-row">
      <div>
        <b>启动时自动检查并更新</b>
        <p>
          开启后，每次通过启动脚本或命令行启动服务前会自动检查新版；断网或超时秒级跳过，不阻塞启动，且始终保护用户数据目录。
          Docker 模式仅提示镜像更新命令，不会修改容器文件。
        </p>
      </div>
      <NSwitch v-model:value="autoUpdateOnStart" aria-label="启动时自动检查并更新" />
    </div>

    <label class="field">
      自定义下载加速镜像前缀（留空使用内置多镜像自动切换）
      <NInput
        v-model:value="updateMirrorUrl"
        placeholder="例如 https://ghfast.top/（留空自动在内置多路国内镜像与直连间切换）"
        clearable
      />
    </label>

    <label class="field">
      自定义远程更新清单地址（可选）
      <NInput
        v-model:value="docsManifestUrl"
        placeholder="留空自动使用内置文档站 mirrors.json / latest.json，不可达时自动降级"
        clearable
      />
    </label>

    <div class="actions">
      <NButton type="primary" :loading="saving" :disabled="checking" @click="saveSettings">保存更新设置</NButton>
      <NButton :loading="checking" :disabled="saving" @click="checkNow">立即检查更新</NButton>
      <NButton
        v-if="localStatus?.has_update"
        secondary
        type="primary"
        :disabled="saving || checking"
        @click="emit('openModal')"
      >
        {{ localStatus.mode === 'docker' ? '查看镜像更新说明' : '查看并立即更新' }}
      </NButton>
    </div>
  </section>
</template>

<style scoped>
.update-settings {
  display: grid;
  gap: 14px;
}

.status-tags {
  display: flex;
  align-items: center;
  gap: 8px;
}

.summary-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  font-size: 13px;
  color: var(--text-secondary);
}

.summary-bar b {
  color: var(--text);
}

.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.setting-row p {
  font-size: 12px;
  color: var(--muted);
  margin-top: 6px;
  line-height: 1.65;
}

.field {
  display: grid;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
</style>
