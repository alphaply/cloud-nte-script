<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NModal, NTag, useMessage } from 'naive-ui'
import { api, timeLabel, type UpdateApplyResult, type UpdateStatus } from './api'
import {
  canTriggerInAppApply,
  formatAssetSize,
  formatPublishedAt,
  installModeLabels,
  summarizeReleaseNotes,
} from './updateUtils'

const props = defineProps<{
  show: boolean
  status: UpdateStatus | null
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  updated: [status: UpdateStatus]
  openSettings: []
}>()

const message = useMessage()
const checking = ref(false)
const applying = ref(false)
const applyBanner = ref<{ type: 'success' | 'info' | 'warning'; text: string } | null>(null)

const visible = computed({
  get: () => props.show,
  set: value => emit('update:show', value),
})

const canApply = computed(() => canTriggerInAppApply(props.status))
const notesText = computed(() => summarizeReleaseNotes(props.status?.release_notes))
const sizeText = computed(() => formatAssetSize(props.status?.asset_size))

async function recheck() {
  checking.value = true
  applyBanner.value = null
  try {
    const next = await api<UpdateStatus>('/system/update/check', 'POST')
    emit('updated', next)
    if (next.last_check_error && !next.has_update) {
      message.warning(next.last_check_error)
    } else if (next.has_update && next.latest_version) {
      message.success(`检测到新版本 v${next.latest_version}`)
    } else {
      message.success(`当前已是最新版本 v${next.current_version}`)
    }
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    checking.value = false
  }
}

async function copyDockerCommand() {
  const cmd = props.status?.docker_update_command
  if (!cmd) return
  try {
    await navigator.clipboard.writeText(cmd)
    message.success('已复制 Docker 更新命令')
  } catch {
    message.info('请手动复制命令：' + cmd)
  }
}

async function applyNow() {
  applying.value = true
  applyBanner.value = null
  try {
    const result = await api<UpdateApplyResult>('/system/update/apply', 'POST')
    if (result.action === 'docker_manual') {
      applyBanner.value = { type: 'info', text: result.message }
    } else if (result.ok && result.action === 'updated') {
      applyBanner.value = {
        type: 'success',
        text: result.message + '（如浏览器连接短暂断开，请数秒后刷新页面）',
      }
      message.success(result.message)
      const next = await api<UpdateStatus>('/system/update').catch(() => null)
      if (next) emit('updated', next)
    } else if (result.ok) {
      applyBanner.value = { type: 'info', text: result.message }
      message.info(result.message)
    } else {
      applyBanner.value = { type: 'warning', text: result.message }
      message.error(result.message)
    }
  } catch (e) {
    message.error((e as Error).message)
  } finally {
    applying.value = false
  }
}
</script>

<template>
  <NModal
    v-model:show="visible"
    preset="card"
    title="版本更新"
    style="width: 560px; max-width: 94vw"
  >
    <div v-if="status" class="update-modal-body">
      <div class="version-banner">
        <div>
          <span class="version-label">当前版本</span>
          <strong>v{{ status.current_version }}</strong>
        </div>
        <span class="arrow">→</span>
        <div>
          <span class="version-label">最新版本</span>
          <strong>{{ status.latest_version ? `v${status.latest_version}` : '未获取到' }}</strong>
        </div>
        <NTag size="small" :bordered="false" type="info">{{ installModeLabels[status.mode] }}</NTag>
      </div>

      <div class="meta-line">
        <span v-if="status.published_at">发布时间：{{ formatPublishedAt(status.published_at) }}</span>
        <span v-if="sizeText">安装包：{{ sizeText }}</span>
        <span v-if="status.last_checked_at">上次检查：{{ timeLabel(status.last_checked_at) }}</span>
      </div>

      <NAlert v-if="status.last_rollback" type="warning" title="最近一次更新已自动回滚">
        版本 v{{ status.last_rollback.from_version }} 已回滚至 v{{ status.last_rollback.to_version }}：{{ status.last_rollback.reason }}
      </NAlert>

      <NAlert v-if="applyBanner" :type="applyBanner.type">
        {{ applyBanner.text }}
      </NAlert>

      <div class="notes-box">
        <b>更新内容</b>
        <pre>{{ notesText }}</pre>
      </div>

      <div v-if="status.mode === 'docker'" class="docker-box">
        <b>Docker / NAS 镜像更新方式</b>
        <p class="helper">Docker 模式不会在容器内修改源码。请在宿主机部署目录执行：</p>
        <div class="cmd-row">
          <code>{{ status.docker_update_command }}</code>
          <NButton size="small" secondary @click="copyDockerCommand">复制</NButton>
        </div>
      </div>

      <NAlert v-else-if="status.cannot_apply_reason" type="info">
        {{ status.cannot_apply_reason }}
      </NAlert>

      <div class="modal-actions">
        <NButton quaternary size="small" @click="visible = false; emit('openSettings')">更新设置</NButton>
        <div class="right-actions">
          <NButton :loading="checking" :disabled="applying" @click="recheck">重新检查</NButton>
          <NButton
            v-if="status.mode !== 'docker'"
            type="primary"
            :disabled="!canApply || checking"
            :loading="applying"
            @click="applyNow"
          >
            立即更新
          </NButton>
        </div>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.update-modal-body {
  display: grid;
  gap: 14px;
}

.version-banner {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
}

.version-banner > div {
  display: grid;
  gap: 2px;
}

.version-label {
  font-size: 11.5px;
  color: var(--muted);
}

.version-banner strong {
  font-size: 16px;
}

.arrow {
  color: var(--muted);
  font-weight: 600;
}

.meta-line {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12.5px;
  color: var(--muted);
}

.notes-box {
  display: grid;
  gap: 8px;
}

.notes-box pre {
  margin: 0;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.65;
  max-height: 220px;
  overflow-y: auto;
}

.docker-box {
  display: grid;
  gap: 8px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
}

.cmd-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cmd-row code {
  flex: 1;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--code-bg);
  font-size: 12.5px;
  overflow-x: auto;
}

.modal-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 4px;
}

.right-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
</style>
