<script setup lang="ts">
import { NButton } from 'naive-ui'
import { timeLabel, type Account } from './api'
import { cloudDuration, passLabel } from './accountBalance'

defineProps<{ balance: Account['cloud_balance']; disabled: boolean; refreshing: boolean }>()
defineEmits<{ refresh: [] }>()
</script>

<template>
  <section class="account-balance" aria-label="云游戏余额">
    <header>
      <h4>云游戏余额</h4>
      <NButton text type="primary" size="small" :loading="refreshing" :disabled="disabled" @click="$emit('refresh')">
        {{ refreshing ? '更新中' : '更新数据' }}
      </NButton>
    </header>
    <dl>
      <div><dt>免费时长</dt><dd>{{ cloudDuration(balance?.free_minutes) }}</dd></div>
      <div><dt>付费时长</dt><dd>{{ cloudDuration(balance?.paid_minutes) }}</dd></div>
      <div><dt>畅玩卡</dt><dd>{{ passLabel(balance) }}</dd></div>
    </dl>
    <p v-if="balance?.membership_expires_at">官网到期时间 {{ balance.membership_expires_at }}</p>
    <p>{{ balance?.observed_at ? '上次采集 ' + timeLabel(balance.observed_at) : '尚无采集数据' }}</p>
    <p v-if="balance?.refresh_error" class="balance-error" role="status">{{ timeLabel(balance.checked_at) }} · {{ balance.refresh_error }}</p>
  </section>
</template>

<style scoped>
.account-balance { padding: 13px 14px; border: 1px solid var(--border); background: var(--surface-muted); border-radius: 10px; }
header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
h4 { font-size: 14px; margin: 0; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 94px), 1fr)); gap: 12px 8px; margin: 12px 0; }
dt, p { font-size: 12px; color: var(--muted); }
dd { margin: 3px 0 0; font-size: 14px; font-weight: 650; font-variant-numeric: tabular-nums; }
p + p { margin-top: 4px; }
.balance-error { color: var(--warning-text); }
</style>
