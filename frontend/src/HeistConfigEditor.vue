<script setup lang="ts">
import { computed } from 'vue'
import { NAlert, NButton, NInputNumber, NSwitch, NTag } from 'naive-ui'
import { cloneData } from './plans'

type HeistPreset = {
  id: string
  name: string
  description: string
  config: Record<string, unknown>
}

const config = defineModel<Record<string, any>>({ required: true })
const props = defineProps<{ catalog?: any }>()

const slots = [1, 2, 3, 4] as const

const fallbackPresets: HeistPreset[] = [
  {
    id: 'route_b_shift',
    name: 'B 线 · 翳 (Shift)',
    description: '1 号翳长按 Shift，3 号薄荷跑图，2/4 号位战斗。早雾在第一部电梯前长按 E 后原地跳攻。',
    config: { team_slot: 1, route: 'B', avoid_method: 'shift', avoider_slot: 1, runner_slot: 3, fighter_slots: [2, 4], restore_party: false },
  },
  {
    id: 'route_b_attack',
    name: 'B 线 · 浔 (攻击)',
    description: '1 号浔长按普攻时停避战，3 号薄荷跑图，2/4 号位战斗清怪。',
    config: { team_slot: null, route: 'B', avoid_method: 'attack', avoider_slot: 1, runner_slot: 3, fighter_slots: [2, 4], restore_party: true },
  },
  {
    id: 'route_c_cankou',
    name: 'C 线 · 残虹 (G)',
    description: '1 号残虹点按 G 隐身穿大厅与藏品层，3 号薄荷跑图，2/4 号位战斗备用。',
    config: { team_slot: null, route: 'C', avoid_method: 'g', avoider_slot: 1, runner_slot: 3, fighter_slots: [2, 4], restore_party: true },
  },
]

const presets = computed<HeistPreset[]>(() =>
  Array.isArray(props.catalog?.heist_presets) && props.catalog.heist_presets.length
    ? props.catalog.heist_presets
    : fallbackPresets,
)

const avoidMode = computed<'shift' | 'attack' | 'none' | 'g'>(() => {
  if (config.value.route === 'C') return 'g'
  if (config.value.avoider_slot == null && !config.value.avoider) return 'none'
  return config.value.avoid_method === 'attack' ? 'attack' : 'shift'
})

const fighterSlots = computed<number[]>(() =>
  Array.isArray(config.value.fighter_slots) ? config.value.fighter_slots : [],
)

function setRoute(route: 'B' | 'C') {
  config.value.route = route
  if (route === 'C') {
    config.value.avoid_method = 'g'
    if (config.value.avoider_slot == null) {
      config.value.avoider_slot = 1
      config.value.avoider = ''
    }
  } else if (config.value.avoid_method === 'g') {
    config.value.avoid_method = 'shift'
  }
}

function setAvoidMode(mode: 'shift' | 'attack' | 'none' | 'g') {
  if (mode === 'g') {
    setRoute('C')
    return
  }
  config.value.route = 'B'
  if (mode === 'none') {
    config.value.avoid_method = 'shift'
    config.value.avoider_slot = null
    config.value.avoider = ''
    return
  }
  config.value.avoid_method = mode
  if (config.value.avoider_slot == null) {
    const fallback = slots.find(s => s !== config.value.runner_slot) ?? 1
    config.value.avoider_slot = fallback
    config.value.avoider = ''
  }
}

function setAvoider(slot: number | null) {
  config.value.avoider_slot = slot
  config.value.avoider = ''
}

function setRunner(slot: number) {
  config.value.runner_slot = slot
  config.value.runner = '薄荷'
}

function toggleFighter(slot: number) {
  const current = [...fighterSlots.value]
  const index = current.indexOf(slot)
  if (index >= 0) {
    if (current.length === 1) return
    current.splice(index, 1)
  } else {
    current.push(slot)
  }
  config.value.fighter_slots = current
  config.value.fighters = []
}

function applyPreset(preset: HeistPreset) {
  Object.assign(config.value, cloneData(preset.config))
  if (config.value.avoider_slot != null) config.value.avoider = ''
  if (Array.isArray(config.value.fighter_slots)) config.value.fighters = []
}

function slotRoles(slot: number): { label: string; tone: 'avoider' | 'runner' | 'fighter' }[] {
  const roles: { label: string; tone: 'avoider' | 'runner' | 'fighter' }[] = []
  if (config.value.avoider_slot === slot) {
    const methodLabel = avoidMode.value === 'g' ? '残虹 G' : avoidMode.value === 'attack' ? '浔 攻击' : '翳 Shift'
    roles.push({ label: `避战 · ${methodLabel}`, tone: 'avoider' })
  }
  if (config.value.runner_slot === slot) {
    roles.push({ label: '跑图 · 薄荷', tone: 'runner' })
  }
  const fIdx = fighterSlots.value.indexOf(slot)
  if (fIdx >= 0) {
    roles.push({ label: fighterSlots.value.length > 1 ? `战斗 ${fIdx + 1}` : '战斗', tone: 'fighter' })
  }
  return roles
}

const warnings = computed(() => {
  const list: string[] = []
  if (config.value.route === 'C' && config.value.avoider_slot == null && !config.value.avoider) {
    list.push('路线 C 必须指定残虹所在的避战号位。')
  }
  if (config.value.runner_slot == null && !config.value.runner) {
    list.push('请选择跑图位（薄荷所在号位）。')
  }
  if (!fighterSlots.value.length && !(config.value.fighters?.length)) {
    list.push('至少需要选择 1 个战斗号位用于电梯前清怪。')
  }
  if (config.value.avoider_slot != null && config.value.avoider_slot === config.value.runner_slot) {
    list.push(`避战位与跑图位均指向 ${config.value.avoider_slot} 号位，请核对队内站位是否预期一致。`)
  }
  return list
})

const routeFlow = computed(() => {
  const av = config.value.avoider_slot ? `${config.value.avoider_slot}号` : '避战位'
  const rn = config.value.runner_slot ? `${config.value.runner_slot}号` : '薄荷'
  const ft = fighterSlots.value.length ? `${fighterSlots.value.join('/')}号` : '战斗位'
  if (config.value.route === 'C') {
    return [`大厅残虹 G 隐身 (${av})`, `LG1 跑图搜刮 (${rn})`, `WP5 残虹切隐身乘梯`, `藏品层残虹隐身全搜`, `薄荷冲撤离点`]
  }
  if (avoidMode.value === 'attack') {
    return [`大厅浔攻击时停 (${av})`, `电梯接战 (${ft})`, `LG1 跑图 (${rn})`, `WP5 时停过怪`, `LG2 搜刮撤离`]
  }
  if (avoidMode.value === 'none') {
    return [`路线 A 无避战直推`, `电梯清怪 (${ft})`, `LG1 跑图 (${rn})`, `LG2 搜刮撤离`]
  }
  return [`柜台潜行 (${av})`, `二门早雾 E 控场`, `电梯清怪开门 (${ft})`, `LG1 跑图 (${rn})`, `LG2 搜刮撤离`]
})

function matchesPreset(preset: HeistPreset) {
  const p = preset.config as Record<string, any>
  return (
    config.value.route === p.route &&
    config.value.avoid_method === p.avoid_method &&
    config.value.avoider_slot === p.avoider_slot &&
    config.value.runner_slot === p.runner_slot &&
    JSON.stringify(fighterSlots.value) === JSON.stringify(p.fighter_slots ?? [])
  )
}
</script>

<template>
  <div class="heist-editor">
    <section class="heist-block">
      <div class="block-head">
        <h4>快速套用方案</h4>
        <span class="block-sub">按 OK-NTE 逻辑一键填入</span>
      </div>
      <div class="preset-pills">
        <button
          v-for="item in presets"
          :key="item.id"
          type="button"
          class="preset-chip"
          :class="{ active: matchesPreset(item) }"
          :title="item.description"
          @click="applyPreset(item)"
        >
          <span>{{ item.name }}</span>
        </button>
      </div>
    </section>

    <section class="heist-block">
      <div class="block-head">
        <h4>选择路径与避战方式</h4>
        <span class="block-sub">两条 OK-NTE 浏览器移植路线</span>
      </div>
      <div class="route-cards">
        <button
          type="button"
          class="route-card"
          :class="{ selected: config.route === 'B' }"
          @click="setRoute('B')"
        >
          <div class="route-card-top">
            <strong>路线 B</strong>
            <NTag size="small" :type="config.route === 'B' ? 'info' : 'default'" round>主力路线</NTag>
          </div>
          <p>可选翳潜行、浔时停或无避战。翳潜行时，早雾在第一部电梯前长按 E，原地跳攻至清场。</p>
        </button>
        <button
          type="button"
          class="route-card"
          :class="{ selected: config.route === 'C' }"
          @click="setRoute('C')"
        >
          <div class="route-card-top">
            <strong>路线 C</strong>
            <NTag size="small" :type="config.route === 'C' ? 'success' : 'default'" round>残虹隐身</NTag>
          </div>
          <p>残虹点按 G 隐身穿行大厅与藏品层，降低接战风险，需要编队中携带残虹。</p>
        </button>
      </div>

      <div class="method-row">
        <span class="row-label">避战方式</span>
        <div v-if="config.route === 'B'" class="pill-group">
          <button type="button" :class="{ active: avoidMode === 'shift' }" @click="setAvoidMode('shift')">长按 Shift · 翳</button>
          <button type="button" :class="{ active: avoidMode === 'attack' }" @click="setAvoidMode('attack')">长按攻击 · 浔</button>
          <button type="button" :class="{ active: avoidMode === 'none' }" @click="setAvoidMode('none')">无避战（路线 A）</button>
        </div>
        <div v-else class="pill-group">
          <button type="button" class="active" @click="setAvoidMode('g')">点按 G · 残虹（路线 C 专属）</button>
        </div>
      </div>

      <div class="flow-preview" aria-label="路线执行阶段预览">
        <span v-for="(step, idx) in routeFlow" :key="step" class="flow-step">
          <span class="flow-node">{{ step }}</span>
          <span v-if="idx < routeFlow.length - 1" class="flow-arrow" aria-hidden="true">→</span>
        </span>
      </div>
    </section>

    <section class="heist-block">
      <div class="block-head">
        <h4>小队 1–4 号位分工</h4>
        <span class="block-sub">对照游戏内编队从上到下 1–4 号位</span>
      </div>

      <div class="formation-strip" aria-label="小队站位总览">
        <div v-for="slot in slots" :key="slot" class="slot-card" :class="{ empty: !slotRoles(slot).length }">
          <span class="slot-num">{{ slot }} 号位</span>
          <div class="slot-badges">
            <span v-for="role in slotRoles(slot)" :key="role.label" class="role-badge" :class="role.tone">{{ role.label }}</span>
            <span v-if="!slotRoles(slot).length" class="role-badge idle">未分配</span>
          </div>
        </div>
      </div>

      <div class="role-controls">
        <div class="role-line">
          <div class="role-meta">
            <b>避战位</b>
            <small>{{ config.route === 'C' ? '残虹所在号位' : avoidMode === 'attack' ? '浔所在号位' : avoidMode === 'shift' ? '翳（狗哥）所在号位' : '当前不启用避战位' }}</small>
          </div>
          <div class="slot-pills">
            <button
              v-if="config.route === 'B'"
              type="button"
              :class="{ active: config.avoider_slot == null }"
              @click="setAvoider(null)"
            >无</button>
            <button
              v-for="slot in slots"
              :key="'av-' + slot"
              type="button"
              :class="{ active: config.avoider_slot === slot }"
              @click="setAvoider(slot)"
            >{{ slot }}</button>
          </div>
        </div>

        <div class="role-line">
          <div class="role-meta">
            <b>跑图位</b>
            <small>薄荷所在号位（负责全程移速与搜刮）</small>
          </div>
          <div class="slot-pills">
            <button
              v-for="slot in slots"
              :key="'rn-' + slot"
              type="button"
              :class="{ active: config.runner_slot === slot }"
              @click="setRunner(slot)"
            >{{ slot }}</button>
          </div>
        </div>

        <div class="role-line">
          <div class="role-meta">
            <b>战斗位（可多选）</b>
            <small>B 线长按 Shift 避战时，早雾优先在第一部电梯前长按 E，再重复空格接普攻。低血量时由健康战斗位接替。</small>
          </div>
          <div class="slot-pills">
            <button
              v-for="slot in slots"
              :key="'ft-' + slot"
              type="button"
              :class="{ active: fighterSlots.includes(slot) }"
              @click="toggleFighter(slot)"
            >{{ slot }}</button>
          </div>
        </div>
      </div>

      <NAlert v-if="warnings.length" type="warning" :show-icon="false" class="heist-warn">
        <div v-for="msg in warnings" :key="msg">{{ msg }}</div>
      </NAlert>
      <p v-if="config.fighter_slots == null && config.fighters?.length" class="legacy-note">
        当前保存了按角色名匹配（{{ config.fighters.join('、') }}），点击上方号位按钮即可切换为固定号位。
      </p>
    </section>

    <section class="heist-block">
      <div class="block-head">
        <h4>轮次与队伍设置</h4>
        <span class="block-sub">血量低于 20% 时自动回维特海默塔补满</span>
      </div>
      <div class="heist-grid">
        <label>
          <span>预设队伍（留空 = 当前队伍）</span>
          <NInputNumber v-model:value="config.team_slot" clearable :min="1" :max="10" placeholder="沿用当前队伍" />
        </label>
        <label>
          <span>最多挑战轮数</span>
          <NInputNumber v-model:value="config.max_rounds" :min="1" :max="100" />
        </label>
        <label>
          <span>累计用时上限（分钟）</span>
          <NInputNumber v-model:value="config.max_minutes" :min="1" :max="240" />
        </label>
        <label>
          <span>单轮失败重试次数</span>
          <NInputNumber :value="config.max_retries ?? 2" :min="0" :max="2" @update:value="v => config.max_retries = v ?? 0" />
        </label>
      </div>
    </section>

    <details class="heist-advanced">
      <summary>高级选项 · 镜头核对与队位恢复</summary>
      <div class="advanced-body">
        <div class="switch-row">
          <div>
            <b>运行前检查镜头设置</b>
            <p>核对云游戏控制设置：「移动镜头修正」= 禁用，「按下锁定镜头回正」= 启用。</p>
          </div>
          <NSwitch
            :value="config.check_camera ?? true"
            aria-label="运行前检查镜头设置"
            @update:value="v => config.check_camera = v"
          />
        </div>
        <div class="switch-row">
          <div>
            <b>结束后恢复原队伍</b>
            <p>指定预设队伍时生效；关闭可保留粉爪队方便连续多轮运行。</p>
          </div>
          <NSwitch
            :value="config.restore_party ?? true"
            aria-label="结束后恢复原队伍"
            @update:value="v => config.restore_party = v"
          />
        </div>
        <p class="advanced-tip">每轮确认安全撤离结算并返回大世界后，记录本局收益、爪爪币与藏品价值。</p>
      </div>
    </details>
  </div>
</template>

<style scoped>
.heist-editor { display: grid; gap: 16px; }
.heist-block { background: #f8fafd; border: 1px solid #e1e8f2; border-radius: 10px; padding: 14px 16px; }
.block-head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
.block-head h4 { margin: 0; font-size: 13px; font-weight: 650; color: #22344a; }
.block-sub { font-size: 11px; color: #6c7d94; }

.preset-pills { display: flex; flex-wrap: wrap; gap: 8px; }
.preset-chip { border: 1px solid #cfdbe9; background: #fff; color: #364b64; border-radius: 999px; padding: 6px 13px; font-size: 12px; font-weight: 550; transition: all .15s ease; }
.preset-chip:hover { border-color: #6a96d1; color: #1d4f99; background: #f1f6fd; }
.preset-chip.active { border-color: #2c62b5; background: #2c62b5; color: #fff; box-shadow: 0 2px 8px #2c62b52c; }

.route-cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.route-card { text-align: left; border: 1.5px solid #dbe3ee; background: #fff; border-radius: 10px; padding: 12px 13px; transition: all .15s ease; display: grid; gap: 6px; align-content: start; }
.route-card:hover { border-color: #88addd; background: #fbfdff; }
.route-card.selected { border-color: #2c62b5; background: #f0f6ff; box-shadow: 0 2px 10px #2c62b518; }
.route-card-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.route-card-top strong { font-size: 14px; color: #1c314b; }
.route-card p { margin: 0; font-size: 12px; line-height: 1.55; color: #5b6d84; }

.method-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 12px; padding-top: 12px; border-top: 1px solid #e6ecf4; flex-wrap: wrap; }
.row-label { font-size: 12px; font-weight: 600; color: #394d66; }
.pill-group { display: flex; flex-wrap: wrap; gap: 6px; }
.pill-group button { border: 1px solid #cfd9e6; background: #fff; color: #445871; border-radius: 7px; padding: 5px 11px; font-size: 12px; transition: all .15s ease; }
.pill-group button:hover { border-color: #7ca3d6; color: #1f4f94; }
.pill-group button.active { border-color: #2b5fad; background: #e8f1fd; color: #194b96; font-weight: 600; }

.flow-preview { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 4px; margin-top: 12px; padding: 9px 11px; background: #fff; border: 1px dashed #d5e0ee; border-radius: 8px; }
.flow-step { display: inline-flex; align-items: center; gap: 4px; }
.flow-node { font-size: 11px; color: #36506e; background: #f2f6fc; border-radius: 5px; padding: 2px 7px; }
.flow-arrow { font-size: 11px; color: #96a7bc; }

.formation-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 14px; }
.slot-card { background: #fff; border: 1px solid #d9e3f0; border-radius: 8px; padding: 8px 9px; display: grid; gap: 6px; align-content: start; min-height: 62px; }
.slot-card.empty { background: #f3f6fa; border-style: dashed; border-color: #d7dfe9; }
.slot-num { font-size: 11px; font-weight: 650; color: #4e637c; }
.slot-badges { display: flex; flex-wrap: wrap; gap: 4px; }
.role-badge { font-size: 11px; line-height: 1.3; padding: 2px 6px; border-radius: 5px; font-weight: 550; }
.role-badge.avoider { background: #ece8ff; color: #4f35a3; }
.role-badge.runner { background: #e2f6ee; color: #186a4c; }
.role-badge.fighter { background: #fff0dc; color: #9a4f0a; }
.role-badge.idle { background: #e9eef4; color: #7e8da1; font-weight: 400; }

.role-controls { display: grid; gap: 10px; }
.role-line { display: flex; align-items: center; justify-content: space-between; gap: 12px; background: #fff; border: 1px solid #e5ebf3; border-radius: 8px; padding: 9px 12px; }
.role-meta { display: grid; gap: 2px; min-width: 0; }
.role-meta b { font-size: 12.5px; color: #23374f; }
.role-meta small { font-size: 11px; color: #6a7c93; line-height: 1.4; }
.slot-pills { display: flex; gap: 5px; flex-shrink: 0; }
.slot-pills button { min-width: 32px; height: 30px; padding: 0 8px; border: 1px solid #cfd9e6; background: #fff; color: #475b73; border-radius: 7px; font-size: 12px; font-weight: 600; transition: all .14s ease; }
.slot-pills button:hover { border-color: #6b96d1; color: #1d4f99; }
.slot-pills button.active { border-color: #2b5fad; background: #2b5fad; color: #fff; }

.heist-warn { margin-top: 10px; font-size: 12px; }
.legacy-note { margin: 8px 0 0; font-size: 11.5px; color: #677a92; }

.heist-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.heist-grid label { display: grid; gap: 6px; font-size: 12px; color: #4a5c72; }

.heist-advanced { border: 1px solid #e1e8f2; border-radius: 10px; padding: 12px 15px; background: #fff; }
.heist-advanced summary { font-size: 12.5px; font-weight: 600; color: #3c5069; cursor: pointer; }
.advanced-body { display: grid; gap: 14px; margin-top: 14px; padding-top: 12px; border-top: 1px solid #edf1f6; }
.switch-row { display: flex; justify-content: space-between; align-items: center; gap: 14px; }
.switch-row b { font-size: 12.5px; color: #24374f; }
.switch-row p { margin: 4px 0 0; font-size: 11.5px; color: #6b7d94; line-height: 1.5; }
.advanced-tip { margin: 0; font-size: 11.5px; color: #6e7f96; }

@media (max-width: 560px) {
  .route-cards, .heist-grid { grid-template-columns: 1fr; }
  .formation-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .role-line { flex-direction: column; align-items: stretch; }
  .slot-pills { justify-content: flex-end; }
}
</style>
