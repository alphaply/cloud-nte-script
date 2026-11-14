<script setup lang="ts">
import { NButton, NEmpty, NTag } from 'naive-ui'
import { timeLabel, type QueueStats } from './api'
defineProps<{ stats: QueueStats | null }>()
defineEmits<{ open: [runId: string] }>()
const labels: Record<string,string> = { waiting:'等待入场',entered:'已进入游戏',timeout:'等待超时',cancelled:'已取消',interrupted:'已中断',failed:'失败',waiting_login:'需重新登录' }
function duration(seconds: number | null | undefined) {
  if (seconds == null) return '—'
  const minutes = Math.floor(seconds / 60)
  return minutes >= 60 ? `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分` : `${minutes} 分 ${Math.floor(seconds % 60)} 秒`
}
</script>
<template>
  <div class="stats">
    <div class="stat"><span>记录排队次数</span><strong>{{ stats?.attempts ?? 0 }}</strong><small>近 {{ stats?.retention_days ?? 7 }} 天，最多 {{ stats?.sample_limit ?? 200 }} 次</small></div>
    <div class="stat"><span>成功进入游戏</span><strong>{{ stats?.entered ?? 0 }}</strong><small>以收到视频流为准</small></div>
    <div class="stat"><span>平均入场等待</span><strong class="queue-average">{{ duration(stats?.average_wait_seconds) }}</strong><small>仅统计成功进入游戏的记录</small></div>
    <div class="stat"><span>等待超时</span><strong>{{ stats?.timeouts ?? 0 }}</strong><small>退出官方队列后释放执行槽</small></div>
  </div>
  <section class="panel" style="margin-bottom:20px">
    <div class="section-title"><h2>当前云端队列</h2><span class="subtle">约每 5 秒采样</span></div>
    <template v-if="stats?.current">
      <div class="diagnostic-grid">
        <div><span>账号 / 节点</span><b>{{ stats.current.account_name }} · {{ stats.current.node || '待识别' }}</b></div>
        <div><span>官方队列位置</span><b>{{ stats.current.position ?? '—' }} / {{ stats.current.total ?? '—' }}</b></div>
        <div><span>已等待</span><b>{{ duration(stats.current.wait_seconds) }}</b></div>
        <div><span>官方预计等待</span><b>{{ stats.current.estimate_minutes == null ? '未提供' : `大于 ${stats.current.estimate_minutes} 分钟` }}</b></div>
      </div>
      <p class="helper">官方预估不是倒计时；助手保持当前节点，不通过反复重连重新排队。最后采样：{{ timeLabel(stats.current.updated_at) }}</p>
      <NButton type="primary" secondary @click="$emit('open', stats.current.run_id)">查看画面与运行详情</NButton>
    </template>
    <NEmpty v-else description="当前没有正在等待的官方云游戏队列" style="padding:32px"/>
  </section>
  <section class="panel">
    <div class="section-title"><h2>排队历史</h2><span class="subtle">每次任务保留最终队列状态</span></div>
    <NEmpty v-if="!stats?.history.length" description="进入官方队列后，统计会自动记录" style="padding:32px"/>
    <div v-else class="table-wrap"><table><thead><tr><th>账号 / 节点</th><th>最后位置</th><th>等待时长</th><th>结果</th><th>开始时间</th><th>操作</th></tr></thead><tbody>
      <tr v-for="item in stats.history" :key="item.run_id">
        <td><b>{{ item.account_name }}</b><small>{{ item.node || '未知节点' }}</small></td>
        <td>{{ item.position ?? '—' }} / {{ item.total ?? '—' }}</td>
        <td>{{ duration(item.wait_seconds) }}</td>
        <td><NTag :type="item.phase==='entered'?'success':item.phase==='waiting'?'info':'default'" size="small">{{ labels[item.phase] || item.phase }}</NTag></td>
        <td>{{ timeLabel(item.created_at) }}</td><td><NButton text @click="$emit('open',item.run_id)">详情</NButton></td>
      </tr>
    </tbody></table></div>
  </section>
</template>
<style scoped>.queue-average { font-size:24px; }</style>
