<script setup lang="ts">
import { computed } from 'vue'
import { coordinatePair } from './runPresentation'
const props = withDefaults(defineProps<{ value: Record<string, any>; depth?: number }>(), { depth: 0 })
const labels: Record<string, string> = {
  step: '模块',
  phase: '阶段',
  stage: '失败阶段',
  execution_phase: '执行位置',
  browser_operation: '浏览器操作',
  browser_failure: '浏览器状态',
  screenshot_source: '截图来源',
  capture_attempts: '取帧尝试次数',
  read_attempts: '状态读取尝试次数',
  status: '状态',
  verified: '已核对',
  code: '原因',
  message: '说明',
  target_name: '目标',
  character: '角色',
  count: '数量',
  cost: '消耗',
  stamina_spent: '体力消耗',
  elapsed_seconds: '耗时（秒）',
  planned_count: '计划次数',
  completed_count: '完成次数',
  stop_reason: '结束原因',
  remaining: '剩余次数',
  gifts_sent: '已赠送',
  claims: '领奖记录',
  details: '详细结果',
  task_phase: '任务阶段',
  runtime_metrics: '性能指标',
  combat_summary: '战斗摘要',
  materials: '培养材料',
  name: '名称',
  owned: '已有',
  needed: '需要',
  reward_verified: '奖励已确认',
  reason: '原因',
  before: '操作前',
  after: '操作后',
  choice: '占卜选择',
  game_date: '游戏日期',
  claim_state: '领取状态',
  result_text: '结果内容',
  stars: '星级',
  business_seconds: '营业用时（秒）',
  cycle_seconds: '整轮用时（秒）',
  setup_seconds: '进店与配队用时（秒）',
  staff: '雇员',
  estimate_700: '700 活力估算',
  rounds: '轮数',
  minutes: '分钟',
  cost_measured: '实际测量消耗',
  zero_vitality_probe: '零活力测试',
  expected_text: '预期文字',
  actual_text: '识别文字',
  order: '订单',
  completed_orders: '已派订单',
  settled_visible: '结算笔数',
  settlement_batches: '结算批次',
  orders: '订单明细',
  refreshed: '免费刷新',
  dispatched: '成功派遣',
  observed_pending: '待提取营收',
  pearls_before: '领取前珍珠贝',
  pearls_after: '领取后珍珠贝',
  pearls_claimed: '本次领取',
  observed_only: '仅观察',
  observation: '画面读数',
  spend_limit: '本次支出上限',
  suggested_bid: '建议报价',
  ceiling: '本轮上限',
  lower: '可证价值下限',
  bid: '本轮报价',
  shadow: '历史调价试算（不执行）',
  ev: '估计均值（不执行）',
  spent: '已确认支出',
  cash_change: '可用余额变化',
  inventory_value: '未出售藏品价值',
  evidence: '依据',
  action: '操作',
  expires: '提交截止时间（单调时钟）',
  confidence: '置信度',
  venue: '观察到的会场',
  field: '场地条件',
  entry_fee: '所选会场每局入场费',
  assets: '我的资产',
  quoted_fee: '确认框入场费',
  lot: '拍品',
  seat_no: '橙色席位（自上而下）',
  displayed_bid: '席位揭价',
  sale_price: '最终成交价',
  actual_value: '藏品总价值',
  reward: '奖励金',
  records: '可见竞拍历史',
  record_time: '记录时间',
  outcome: '竞拍结果',
  highest_bid: '全场最高出价',
  reported_income: '历史记录收益',
  lobby_restored: '已返回原会场',
  net_income: '本局净收益',
  committed: '待对账金额',
  matches: '已结算局数',
  round_no: '当前回合',
  estimate: '系统估价',
  entered: '回读金额',
  balance: '余额',
  submitted: '已提交',
  seconds: '秒数',
  photos: '拍照数',
  published: '发帖数',
  interacted: '互动数',
  like: '点赞',
  follow: '关注',
  comment: '评论',
  this_run: '本轮新增',
  pending: '待核对项',
  activity: '活跃度',
  thresholds: '领取档位',
  reward_batches: '奖励批次',
  weekly_skipped: '巡礼跳过',
  cultivation_snapshot: '培养快照',
  account_observation: '资源读数',
  resource: '资源类型',
  value: '当前值',
  capacity: '上限',
  source: '来源',
  route: '路线',
  leg_index: '路段',
  leg_name: '路段名称',
  waypoint_index: '路点',
  position: '车位',
  target: '目标位置',
  map_pose: '停车地图读数',
  game_day: '游戏日',
  total_points: '总点位',
  run_battles: '本轮战斗',
  battles: '累计战斗',
  index: '步骤序号',
  total: '总步骤数',
  acquisition_text: '获取说明',
  source_reason: '来源依据',
  house: '房产',
  observed_at: '采样时间',
  automatic_runs: '自动循环',
  explanation: '说明',
  plan: '执行计划',
  state: '状态',
  run_materials: '本轮实收',
  run_visited: '本轮到访',
  point_battles: '各点战斗',
  unread_receipts: '待核对掉落',
  battle_pass: '通行证领取',
  mission_claims: '环期任务领取',
  reward_claimed: '历练奖赏领取',
}
const values: Record<string, string> = {
  succeeded: '已完成',
  partial: '部分完成',
  skipped: '已跳过',
  failed: '失败',
  insufficient_stamina: '体力不足',
  completed: '计划完成',
  cultivation: '培养优先',
  configured: '已配置',
  empty: '未设置',
  cultivation_console: '推荐空幕',
  step_started: '模块开始',
  auction: '即刻落槌竞价',
  auction_observe: '观察竞价画面',
  auction_decision: '竞价决策',
  observe: '仅观察',
  bid: '报价',
  withdraw: '放弃',
  use_instrument: '使用已有仪器',
  pause: '暂停',
  lobby: '活动大厅',
  venues: '选择会场',
  admission: '等待确认入场费',
  matching: '匹配中或已匹配',
  profile: '竞拍个人信息',
  history: '竞拍历史',
  bidding: '竞价画面',
  cleared: '报价输入框为空',
  editing: '报价输入中',
  waiting: '出价按钮不可见',
  revealed: '席位已揭价',
  locked: '已提交或等待',
  out: '弃权或淘汰',
  timeout: '超时',
  expired: '计时结束，等待核实',
  settlement: '疑似结算',
  blocked: '阻断提示',
  unknown: '未确认',
  enter_stream: '连接云游戏',
  enter_world: '进入大世界',
  execute_task: '游戏任务',
  sample_stamina: '采集体力',
  return_from_stamina_screen: '体力采集后返回大世界',
  run_modules: '执行清单模块',
  captured_after_failure: '失败后取得的新画面',
  last_verified_frame: '最后一次确认的画面',
  screenshot_unavailable: '截图未能取得',
  frame_context_changed: '页面上下文正在切换',
  command_error: '操作返回异常',
  round_limit: '达到轮数上限',
  pending: '待核对',
  confirmed: '已确认',
  witch_divination: '魔女之家占卜',
  stamina_or_budget_limit: '体力或配置预算不足',
  dispatched: '已派遣',
  in_progress: '派遣中',
  order_limit: '同类上限',
  dispatch_limit: '名额已满',
  cultivation_blocked: '培养目标受阻',
  stamina: '体力',
  weekly_remaining: '周本剩余次数',
  vitality: '都市活力',
}
const HIDDEN_KEYS = new Set([
  'event_id',
  'account_uid',
  'module_id',
  'recorded_at',
  'template_png',
  'message',
  'region',
  'task_phase',
])
const entries = computed(() =>
  Object.entries(props.value || {}).filter(([key, val]) => {
    if (HIDDEN_KEYS.has(key) || val == null) return false
    if (typeof val === 'object' && !Array.isArray(val) && Object.keys(val).length === 0) return false
    if (Array.isArray(val) && val.length === 0) return false
    return true
  })
)
function format(value: any) {
  return typeof value === 'boolean'
    ? value
      ? '是'
      : '否'
    : typeof value === 'number'
      ? String(Math.round(value * 100) / 100)
      : values[String(value)] || String(value)
}
</script>
<template>
  <div class="event-fields">
    <template v-for="[key, val] in entries" :key="key">
      <div v-if="typeof val !== 'object' || (['position','target'].includes(key) && coordinatePair(val))" class="event-field">
        <span>{{ labels[key] || key }}</span>
        <b>{{ typeof val === 'object' ? coordinatePair(val) : format(val) }}</b>
      </div>
      <div v-else-if="depth < 3 && Object.keys(val).length" class="event-group">
        <div class="event-group-title">
          {{ labels[key] || key }}
          <small v-if="Array.isArray(val)">{{ val.length }} 项</small>
        </div>
        <template v-if="Array.isArray(val)">
          <div v-for="(item, i) in val" :key="i" class="event-item">
            <EventFields v-if="item && typeof item === 'object'" :value="item" :depth="depth + 1" />
            <span v-else>{{ format(item) }}</span>
          </div>
        </template>
        <div v-else class="event-nested">
          <EventFields :value="val" :depth="depth + 1" />
        </div>
      </div>
    </template>
  </div>
</template>
<style scoped>
.event-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:6px 18px}
.event-field{display:flex;gap:12px;justify-content:space-between;align-items:baseline;padding:5px 0;border-bottom:1px dashed var(--border);font-size:13.5px;min-width:0}
.event-field>span{color:var(--muted);flex-shrink:0}
.event-field>b{font-weight:500;color:var(--text);overflow-wrap:anywhere;text-align:right}
.event-group{grid-column:1/-1;margin-top:6px;padding-top:4px}
.event-group-title{font-size:13px;font-weight:600;color:var(--text-secondary);margin-bottom:6px}
.event-group-title small{color:var(--muted);font-weight:400;margin-left:8px}
.event-item,.event-nested{border-left:2px solid var(--accent-border);padding:6px 12px;margin:4px 0;background:var(--surface);border-radius:0 6px 6px 0}
</style>
