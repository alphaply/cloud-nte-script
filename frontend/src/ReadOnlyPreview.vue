<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { NButton, NTag, NAlert } from 'naive-ui'
import { apiPath, shareId } from './api'
import { useHeistHandoff } from './useHeistHandoff'

const props = defineProps<{ runId: string; controlSupported: boolean }>()
const canvas = ref<HTMLCanvasElement>()
const hasFrame = ref(false)
const viewing = ref(true)
const status = ref('正在连接实时画面')
const expanded = ref(false)
const fps = ref(0)
const locked = ref(false)
const lockNotice = ref('')
const { state, manual, connected, disconnected, connect, close, input, keyboard, release, send } =
  useHeistHandoff(props.runId)
let frameTag = ''
let measured = performance.now()
let frames = 0
let lastPoint = 0
let cameraX = 0
let cameraY = 0

const connectionTag = computed(() => {
  if (!props.controlSupported) return { type: 'warning' as const, text: '后台需重启更新' }
  if (!viewing.value) return { type: 'default' as const, text: '画面已暂停' }
  if (manual.value) return { type: 'success' as const, text: locked.value ? '可操控 · 锁定鼠标' : '可操控 · 已暂停接管' }
  if (disconnected.value) return { type: 'error' as const, text: '控制已断线' }
  if (!connected.value && props.controlSupported && !shareId) return { type: 'info' as const, text: '连接控制中' }
  if (hasFrame.value) return { type: 'info' as const, text: '只读观看' }
  return { type: 'default' as const, text: '连接中' }
})

const controlLabel = computed(() => {
  if (!props.controlSupported) return '后台需更新并重启'
  if (!connected.value) return disconnected.value ? '控制服务未连接' : '正在连接控制'
  if (state.value.occupied && !state.value.mine) return '其他窗口正在接管'
  return (
    {
      unavailable: '此阶段仅可观看',
      running: '暂停并接管',
      pending: '等待当前按键松开',
      checking: '正在核对暂停画面',
      paused: state.value.mine ? '交还控制并继续' : '接管已暂停的任务',
    } as Record<string, string>
  )[state.value.state] || '暂停并接管'
})

function safeRelease() {
  release()
  cameraX = cameraY = 0
  locked.value = false
}

function toggleControl() {
  if (!hasFrame.value || !viewing.value) return
  if (manual.value) {
    safeRelease()
    send('resume')
  } else {
    lockNotice.value = ''
    send('take')
  }
}

async function expand(value: boolean) {
  safeRelease()
  expanded.value = value
  refresh()
  await nextTick()
  if (value) canvas.value?.focus()
}

watch(manual, async value => {
  if (value) {
    await nextTick()
    canvas.value?.focus()
  } else {
    safeRelease()
  }
})

function coords(e: PointerEvent) {
  const r = canvas.value!.getBoundingClientRect()
  return {
    x: Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)),
    y: Math.max(0, Math.min(1, (e.clientY - r.top) / r.height)),
  }
}

function pointer(e: PointerEvent) {
  if (!manual.value) return
  const isLocked = document.pointerLockElement === canvas.value
  if (e.type === 'pointermove') {
    if (isLocked) {
      cameraX += e.movementX
      cameraY += e.movementY
      if (performance.now() - lastPoint < 18) return
      lastPoint = performance.now()
      if (cameraX || cameraY) {
        input('move', {
          dx: Math.max(-1000, Math.min(1000, cameraX)),
          dy: Math.max(-1000, Math.min(1000, cameraY)),
        })
        cameraX = cameraY = 0
      }
      return
    }
    if (performance.now() - lastPoint < 65) return
    lastPoint = performance.now()
    input('pointer_move', coords(e))
  } else if (e.button === 0) {
    e.preventDefault()
    if (e.type === 'pointerdown') {
      canvas.value?.focus()
      if (!isLocked) canvas.value?.setPointerCapture(e.pointerId)
    }
    if (isLocked) {
      input(e.type === 'pointerdown' ? 'pointer_down' : 'pointer_up', { x: 0.5, y: 0.5 })
    } else {
      input(e.type === 'pointerdown' ? 'pointer_down' : 'pointer_up', coords(e))
    }
  }
}

function handleKey(e: KeyboardEvent) {
  if (e.code === 'Escape' && document.pointerLockElement === canvas.value) {
    return
  }
  keyboard(e)
}

async function toggleLockMouse() {
  if (!manual.value || !canvas.value) return
  lockNotice.value = ''
  if (document.pointerLockElement === canvas.value) {
    safeRelease()
    return
  }
  try {
    canvas.value.focus({ preventScroll: true })
    await canvas.value.requestPointerLock()
  } catch {
    locked.value = false
    lockNotice.value = '浏览器拒绝锁定鼠标，已保留普通光标模式'
  }
}

function onPointerLockChange() {
  const isMine = !!canvas.value && document.pointerLockElement === canvas.value
  if (locked.value && !isMine) {
    safeRelease()
  } else {
    locked.value = isMine
  }
}

function onPointerLockError() {
  locked.value = false
  lockNotice.value = '浏览器未开启鼠标锁定权限，已保留普通光标模式'
}

function visibility() {
  if (document.hidden) {
    safeRelease()
    if (state.value.mine) send('drop')
    if (expanded.value) void expand(false)
  }
  refresh()
}

function blur() {
  safeRelease()
  if (state.value.mine) send('drop')
}

let generation = 0
let request: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let paint = 0
function stop() {
  generation++
  request?.abort()
  clearTimeout(timer)
  cancelAnimationFrame(paint)
}
async function pull(id: number) {
  if (id !== generation || document.hidden || !viewing.value) return
  const start = performance.now()
  const controller = new AbortController()
  request = controller
  const warn = setTimeout(() => {
    if (id === generation) status.value = '画面延迟，等待新帧'
  }, 1500)
  const timeout = setTimeout(() => controller.abort(), 5000)
  let delay = 42
  try {
    const res = await fetch(apiPath('/runs/' + props.runId + '/preview'), {
      signal: controller.signal,
      cache: 'no-store',
      headers: frameTag ? { 'If-None-Match': frameTag } : {},
    })
    if (res.status === 304) {
      if (performance.now() - measured > 1500) {
        fps.value = 0
        frames = 0
        measured = performance.now()
      }
      return
    }
    if (!res.ok || res.status === 204) throw new Error('画面暂未就绪')
    const bitmap = await createImageBitmap(await res.blob())
    try {
      if (id !== generation || !canvas.value) return
      const screen = canvas.value
      if (screen.width !== bitmap.width || screen.height !== bitmap.height) {
        screen.width = bitmap.width
        screen.height = bitmap.height
      }
      screen.style.setProperty('--frame-ratio', String(bitmap.width / bitmap.height))
      screen.getContext('2d')!.drawImage(bitmap, 0, 0)
      frameTag = res.headers.get('ETag') || ''
      hasFrame.value = true
      frames++
      const now = performance.now()
      if (now - measured >= 1000) {
        fps.value = Math.round((frames * 1000) / (now - measured))
        frames = 0
        measured = now
      }
      status.value = manual.value ? '可操控' : '只读观看'
    } finally {
      bitmap.close()
    }
  } catch {
    if (id === generation) status.value = hasFrame.value ? '画面延迟，保留上一帧' : '正在等待实时画面'
    delay = 750
  } finally {
    clearTimeout(warn)
    clearTimeout(timeout)
    if (id === generation) {
      paint = requestAnimationFrame(() => {
        timer = setTimeout(() => void pull(id), Math.max(0, delay - (performance.now() - start)))
      })
    }
  }
}
function refresh() {
  stop()
  if (viewing.value && !document.hidden) void pull(generation)
  else status.value = '画面已暂停'
}
onMounted(() => {
  if (props.controlSupported && !shareId) connect()
  document.addEventListener('visibilitychange', visibility)
  document.addEventListener('pointerlockchange', onPointerLockChange)
  document.addEventListener('pointerlockerror', onPointerLockError)
  window.addEventListener('blur', blur)
  refresh()
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', visibility)
  document.removeEventListener('pointerlockchange', onPointerLockChange)
  document.removeEventListener('pointerlockerror', onPointerLockError)
  window.removeEventListener('blur', blur)
  safeRelease()
  close()
  stop()
})
</script>
<template>
  <Teleport to="body" :disabled="!expanded">
    <section class="game-preview" :class="{ expanded }" :role="expanded ? 'dialog' : undefined" :aria-modal="expanded || undefined" aria-label="云游戏实时画面">
      <div class="live-toolbar">
        <div class="status-cluster">
          <NTag size="small" :bordered="false" :type="connectionTag.type">{{ connectionTag.text }}</NTag>
          <span class="fps-chip" role="status">{{ status }}<template v-if="hasFrame && viewing"> · {{ fps }} FPS</template></span>
        </div>
        <div class="toolbar-actions">
          <NButton
            v-if="!shareId"
            size="small"
            :type="manual ? 'warning' : 'primary'"
            :secondary="!manual"
            :disabled="!viewing || !hasFrame || !connected || state.state === 'unavailable' || state.state === 'pending' || state.state === 'checking' || (state.occupied && !state.mine)"
            @click="toggleControl"
          >{{ controlLabel }}</NButton>
          <NButton v-if="manual" size="small" :type="locked ? 'warning' : 'default'" @click="toggleLockMouse">
            {{ locked ? '释放鼠标 (Esc)' : '锁定鼠标' }}
          </NButton>
          <NButton v-if="!state.mine" size="small" @click="viewing = !viewing; refresh()">{{ viewing ? '暂停观看' : '恢复观看' }}</NButton>
          <NButton size="small" @click="expand(!expanded)">{{ expanded ? '收起画面' : '放大画面' }}</NButton>
        </div>
      </div>
      <NAlert v-if="lockNotice" type="info" closable style="margin-bottom:8px" @close="lockNotice=''">{{ lockNotice }}</NAlert>
      <p v-if="state.segment" class="stage" role="status">
        {{ state.segment }}
        <template v-if="manual"> · 后台已暂停等待接管，可直接点击画面操作或开启「锁定鼠标」转视角；交还前请恢复站位与朝向。</template>
        <template v-else-if="state.state === 'paused'"> · 已暂停，等待接管</template>
        <span v-if="state.reason"> · {{ state.reason }}</span>
      </p>
      <div class="preview-screen">
        <canvas
          ref="canvas"
          v-show="hasFrame"
          tabindex="0"
          aria-label="云游戏画面"
          @keydown="handleKey"
          @keyup="handleKey"
          @blur="safeRelease"
          @contextmenu.prevent
          @pointerdown="pointer"
          @pointermove="pointer"
          @pointerup="pointer"
          @pointercancel="safeRelease"
          @wheel="e => { if (manual) { e.preventDefault(); input('wheel', { dx: Math.max(-1000, Math.min(1000, e.deltaX)), dy: Math.max(-1000, Math.min(1000, e.deltaY)) }) } }"
        ></canvas>
        <span v-if="!hasFrame">等待云游戏画面…</span>
      </div>
    </section>
  </Teleport>
</template>
<style scoped>
.game-preview{width:100%}.live-toolbar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;margin-bottom:10px}
.status-cluster,.toolbar-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.fps-chip{font-size:12px;color:#64748b;font-variant-numeric:tabular-nums}
.game-preview.expanded{position:fixed;inset:0;z-index:9999;display:flex;flex-direction:column;padding:14px;background:#0b1120;color:#edf3fa;box-sizing:border-box}
.expanded .live-toolbar{background:#111827;color:#e2e8f0;padding:8px 12px;border-radius:8px;border:1px solid #1f2937}
.stage{margin:6px 0 10px;padding:8px 12px;border-radius:8px;background:#f8fafc;border:1px solid #e2e8f0;font-size:12px;color:#334155}
.expanded .stage{background:#1e293b;border-color:#334155;color:#e2e8f0}
.preview-screen{aspect-ratio:16/9;background:#0f172a;color:#cbd5e1;display:grid;place-items:center;border-radius:10px;border:1px solid #1e293b;overflow:hidden;container-type:size}
.preview-screen canvas{display:block;width:100%;height:auto;touch-action:none;outline:none}
.expanded .preview-screen{flex:1;min-height:0;aspect-ratio:auto}
.expanded canvas{width:min(100cqw,calc(100cqh * var(--frame-ratio,1.77778)));height:auto}
</style>
