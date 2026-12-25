<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Activity, Crosshair, Gamepad2, Lock, ScanSearch, Smartphone, VideoOff, X } from 'lucide-vue-next'
import OverlayLayer from './OverlayLayer.vue'
import { isKeepaliveMessage, isStreamStale } from './frameHealth'
import { diffMouseButtons, INDEX_TO_BUTTON, maskAfterDown, maskAfterUp } from './pointerButtons'
import { endpoint, idle, mine, notice, phases, readonly, release, request, session, toolLabels } from './wsClient'

const emit = defineEmits<{ pick: [x: number, y: number]; openDebug: [] }>()
const picture = ref<HTMLCanvasElement>()
const coord = ref('')
const locked = ref(false)
const stage = ref<HTMLElement>()
const large = ref(false)
const status = computed(() => session.status)
const recording = computed(() => Boolean(status.value.recording))
const editor = computed(() => !readonly && status.value.cloud_editor)
const closingEditor = ref(false)

async function cancelEditor() {
  if (closingEditor.value || !editor.value) return
  closingEditor.value = true
  try {
    const ok = await request('cancel_cloud_editor', { id: session.lease, expected: editor.value })
    notice(ok ? '已关闭云端输入框，请核对游戏画面' : '输入框状态已变，请核对当前画面', !ok)
  } catch (e) { notice(e) }
  finally { closingEditor.value = false }
}

const progress = computed(() => status.value.agent?.progress)
const action = computed(() => progress.value?.tool || '')
const agentChip = computed(() => {
  if (status.value.agent?.running && progress.value) {
    return [
      `第 ${progress.value.step}${status.value.agent_max_steps == null ? '' : ' / ' + status.value.agent_max_steps} 步`,
      phases[progress.value.phase],
      toolLabels[action.value] || action.value,
    ].filter(Boolean).join(' · ')
  }
  if (status.value.agent_paused) return 'Agent 已暂停，核对画面后在抽屉继续'
  return ''
})

function unpark() {
  if (!idle.value || !status.value.parked_in_menu) return
  request('schedule', { steps: [{ name: 'map', snapshot: false, wait: .2 }] }).catch(notice)
}
function screenChange() { large.value = document.fullscreenElement === stage.value }
async function toggleScreen() {
  try {
    if (large.value) await document.exitFullscreen()
    else await stage.value?.requestFullscreen()
  } catch { notice('当前浏览器无法切换全屏', true) }
}
watch(() => status.value.approval_id, id => { if (id && large.value) void toggleScreen() })
async function openDebug() {
  if (large.value) await toggleScreen()
  emit('openDebug')
}

let frames: WebSocket | undefined
let retry = 0
let tick = 0
let watchdog = 0
let count = 0
let lastAlive = 0
let disposed = false

function lostStream() {
  session.live = false
  session.staticFrame = false
  session.fps = count = lastAlive = 0
  origin = undefined
  if (mine.value || session.acquiring) release()
}

function stream() {
  const ws = frames = new WebSocket(endpoint('frames?keepalive=1'))
  // Frames and pending bitmaps belong to this socket alone. A late decode
  // from a closed connection must never make the next one look live.
  let next: { blob: Blob; received: number } | undefined
  let decoding = false
  const current = () => !disposed && frames === ws && ws.readyState === WebSocket.OPEN
  async function paint() {
    decoding = true
    try {
      while (next && current()) {
        const { blob, received } = next
        next = undefined
        const image = await createImageBitmap(blob)
        try {
          if (!current()) return
          if (isStreamStale(received, performance.now())) {
            lostStream()
            ws.close()
            return
          }
          const canvas = picture.value!
          if (canvas.width !== image.width || canvas.height !== image.height) {
            canvas.width = image.width
            canvas.height = image.height
            canvas.parentElement!.style.aspectRatio = `${image.width}/${image.height}`
          }
          canvas.getContext('2d', { alpha: false })!.drawImage(image, 0, 0)
          // Existing offline preview probes also read these intrinsic image properties.
          Object.assign(canvas, { naturalWidth: image.width, naturalHeight: image.height, complete: true })
          count++
          lastAlive = received
          session.live = true
          session.staticFrame = false
        } finally { image.close() }
      }
    } catch {
      if (current()) {
        lostStream()
        notice('画面解码失败，正在重新连接', true)
        ws.close()
      }
    } finally {
      decoding = false
    }
  }
  ws.onmessage = e => {
    if (!current()) return
    if (typeof e.data === 'string') {
      if (session.live && !decoding && !isStreamStale(lastAlive, performance.now()) && isKeepaliveMessage(e.data)) {
        lastAlive = performance.now()
        session.staticFrame = true
      }
      return
    }
    if (!(e.data instanceof Blob)) return
    next = { blob: e.data, received: performance.now() }
    if (!decoding) void paint()
  }
  ws.onclose = () => {
    if (frames !== ws || disposed) return
    lostStream()
    retry = window.setTimeout(stream, 1000)
  }
}

const keys = new Set<string>()
let pressedMask = 0
let origin: [number, number] | undefined
function point(e: PointerEvent): [number, number] {
  const rect = picture.value!.getBoundingClientRect()
  const unit = (n: number) => +Math.min(1, Math.max(0, n)).toFixed(5)
  return [unit((e.clientX - rect.left) / rect.width), unit((e.clientY - rect.top) / rect.height)]
}
function input(type: string, fields: Record<string, unknown>) {
  if (!mine.value || ((session.recordingBusy || editor.value) && type !== 'key_up' && type !== 'up')) return
  const id = session.lease
  const start = performance.now()
  const driving = session.status.recording && !session.status.demo
  if (driving && type !== 'move' && !/^(Key[WASD]|Space|ShiftLeft|ShiftRight)$/.test(String(fields.key))) return
  request(type, { ...fields, id }).then(ok => {
    if (session.lease !== id) return
    if (!ok || (driving && performance.now() - start > 150)) {
      release()
      notice('输入失效或驾驶输入延迟超过 150 ms，已交还控制', true)
    }
  }).catch(e => { if (session.lease === id) release(); notice(e) })
}
function syncButtons(nextMask: number, x: number, y: number) {
  const changes = diffMouseButtons(pressedMask, nextMask)
  pressedMask = nextMask & 7
  for (const change of changes) {
    input(change.type, { button: change.button, ...(!locked.value && { x, y }) })
  }
}
function down(e: PointerEvent) {
  if (readonly || !session.live || editor.value || session.recordingBusy || !INDEX_TO_BUTTON[e.button]) return
  e.preventDefault()
  const [x, y] = point(e)
  if (!locked.value) picture.value!.setPointerCapture(e.pointerId)
  if (mine.value) {
    ;(document.activeElement as HTMLElement)?.blur()
    syncButtons(maskAfterDown(pressedMask, e.button, e.buttons), x, y)
  } else if (session.picking) {
    session.picking = false
    emit('pick', x, y)
  } else {
    origin = [x, y]
    session.roi = null
    session.hits = []
  }
}
function up(e: PointerEvent) {
  if (origin && session.roi && (!session.roi[2] || !session.roi[3])) session.roi = null
  origin = undefined
  const [x, y] = point(e)
  if (!mine.value) return
  if (pressedMask) {
    syncButtons(maskAfterUp(pressedMask, e.button, e.buttons), x, y)
  }
}
let raf = 0, dx = 0, dy = 0, position: [number, number] | undefined
function flush() {
  cancelAnimationFrame(raf)
  raf = 0
  if (dx || dy) input('move', { dx, dy })
  if (position) input('point', { x: position[0], y: position[1] })
  dx = dy = 0
  position = undefined
}
function move(e: PointerEvent) {
  const [x, y] = point(e)
  coord.value = `${x.toFixed(4)} / ${y.toFixed(4)}`
  if (mine.value) {
    const nextMask = e.buttons & 7
    if (pressedMask && nextMask !== pressedMask) {
      // Absolute button edges already carry x/y. Injecting a redundant point
      // between down/up turns a stationary secondary click into a drag.
      if (locked.value) { dx += e.movementX; dy += e.movementY }
      flush()
      syncButtons(nextMask, x, y)
      return
    }
    if (locked.value) { dx += e.movementX; dy += e.movementY }
    else position = [x, y]
    raf ||= requestAnimationFrame(flush)
  } else if (origin) {
    const [a, b] = origin
    session.roi = [Math.min(x, a), Math.min(y, b), +Math.abs(a - x).toFixed(5), +Math.abs(b - y).toFixed(5)]
  }
}
function wheel(e: WheelEvent) {
  if (!mine.value) return
  e.preventDefault()
  flush()
  input('wheel', { dx: e.deltaX, dy: e.deltaY })
}
let escapeTimer = 0
let escapeAt = -Infinity
function localFocus(target: EventTarget | null) {
  return target instanceof HTMLElement && (target.isContentEditable ||
    !!target.closest('input, textarea, select, dialog, button, summary, a[href]'))
}
function resetEscape() {
  clearTimeout(escapeTimer)
  escapeAt = -Infinity
}
function keyboard(e: KeyboardEvent) {
  if (readonly || e.repeat) return
  // Key-up still belongs to the game when focus changed during a hold.
  if (e.type === 'keyup' && keys.delete(e.code)) {
    e.preventDefault()
    input('key_up', { key: e.code })
    return
  }
  if (e.code !== 'F8' && (localFocus(e.target) || e.isComposing)) return
  if (e.code === 'F8' || e.code === 'Escape') {
    if (e.type === 'keyup') return
    if (e.code === 'F8' || performance.now() - escapeAt < 350) {
      e.preventDefault()
      resetEscape()
      release(true)
      return
    }
    escapeAt = performance.now()
    if (mine.value && !locked.value && !editor.value && !session.recordingBusy) {
      e.preventDefault()
      escapeTimer = window.setTimeout(() => {
        if (localFocus(document.activeElement) || editor.value || session.recordingBusy) return
        input('key_down', { key: 'Escape' })
        input('key_up', { key: 'Escape' })
      }, 350)
    }
    return
  }
  if (!mine.value || editor.value || session.recordingBusy || e.type !== 'keydown') return
  if (!/^(Key[A-Z]|Digit\d|(Shift|Control|Alt)(Left|Right)|Space|Tab|Enter|Arrow(Left|Right|Up|Down)|F([1-9]|1[0-2])|Backspace)$/.test(e.code)) return
  e.preventDefault()
  keys.add(e.code)
  input('key_down', { key: e.code })
}
function blur() {
  resetEscape()
  origin = undefined
  if (mine.value || session.acquiring) release()
}
function lockChange() {
  if (locked.value && document.pointerLockElement !== picture.value) {
    releaseButtons()
    dx = dy = 0
  }
  locked.value = document.pointerLockElement === picture.value
  if (locked.value && (!mine.value || editor.value)) document.exitPointerLock()
}
async function lock(event: MouseEvent) {
  if (!mine.value || editor.value) return
  ;(event.currentTarget as HTMLElement).blur()
  try {
    if (locked.value) document.exitPointerLock()
    else await picture.value?.requestPointerLock()
  } catch { notice('鼠标锁定失败，请再次点击', true) }
}

function releaseButtons() {
  for (const { button } of diffMouseButtons(pressedMask, 0)) input('up', { button })
  pressedMask = 0
}
watch(editor, visible => {
  if (!visible) return
  origin = undefined
  resetEscape()
  for (const key of keys) input('key_up', { key })
  keys.clear()
  releaseButtons()
  if (locked.value) document.exitPointerLock()
})
watch(mine, active => {
  origin = undefined
  resetEscape()
  if (!active) {
    keys.clear()
    pressedMask = 0
    flush()
    if (locked.value) document.exitPointerLock()
  }
})
onMounted(() => {
  stream()
  document.addEventListener('fullscreenchange', screenChange)
  tick = window.setInterval(() => {
    session.fps = count
    count = 0
  }, 1000)
  watchdog = window.setInterval(() => {
    if (isStreamStale(lastAlive, performance.now())) {
      lostStream()
      frames?.close()
    }
  }, 200)
  if (readonly) return
  document.addEventListener('pointerlockchange', lockChange)
  window.addEventListener('keydown', keyboard, true)
  window.addEventListener('keyup', keyboard, true)
  window.addEventListener('blur', blur)
  window.addEventListener('pagehide', blur)
})
onBeforeUnmount(() => {
  document.removeEventListener('fullscreenchange', screenChange)
  disposed = true
  clearTimeout(retry)
  clearInterval(tick)
  clearInterval(watchdog)
  clearTimeout(escapeTimer)
  cancelAnimationFrame(raf)
  frames?.close()
  lostStream()
  document.removeEventListener('pointerlockchange', lockChange)
  window.removeEventListener('keydown', keyboard, true)
  window.removeEventListener('keyup', keyboard, true)
  window.removeEventListener('blur', blur)
  window.removeEventListener('pagehide', blur)
})

defineExpose({ toggleScreen })
</script>

<template>
  <section ref="stage" class="stage" :class="{ controlling: mine, recording }">
    <div class="viewport">
      <div class="picture-wrap">
        <canvas
          id="picture"
          ref="picture"
          aria-label="游戏实时画面"
          @contextmenu.prevent
          @pointerdown="flush(); down($event)"
          @pointerup="flush(); up($event)"
          @pointermove="move"
          @pointerleave="coord = ''"
          @pointercancel="blur"
          @wheel="wheel"
        />
        <OverlayLayer />

        <!-- Lightweight floating HUD badges -->
        <div v-if="!readonly" class="stage-float top-left">
          <div v-if="recording" class="float-chip rec">
            <span class="dot rec-dot" />
            <span v-if="!mine">其他页面正在录制</span>
            <span v-else-if="status.demo">{{ status.demo_info?.capture_frames ? '示范录制中 · F8 保留草稿' : '仅录制操作 · F8 不保留草稿' }}</span>
            <span v-else>营地路线录制中 · 仅记录驾驶输入</span>
          </div>
          <div v-else-if="mine" class="float-chip active">
            <Gamepad2 :size="13" />
            <span>操控中 · 按 F8 交还</span>
          </div>
          <div v-else-if="session.picking" class="float-chip accent">
            <Crosshair :size="13" />
            <span>点击画面拾取坐标</span>
          </div>
          <div v-else-if="agentChip" class="float-chip">
            <Activity :size="13" />
            <span>{{ agentChip }}</span>
          </div>
          <div v-if="mine && status.take_request" class="float-chip warn">
            <span>{{ status.take_request.slice(0, 6) }} 请求接管</span>
          </div>
          <button v-if="status.parked_in_menu && !mine" class="float-btn" :disabled="!idle" @click="unpark">
            <Smartphone :size="13" />收起手机
          </button>
        </div>

        <div v-if="!readonly" class="stage-float top-right">
          <button v-if="mine" class="float-btn lock-btn" @click="lock">
            <Lock :size="13" />
            <span>{{ locked ? '退出视角锁定 (Esc)' : '锁定视角 (Esc 退出)' }}</span>
          </button>
          <span v-else-if="coord && session.roi" class="float-chip mono">{{ coord }}</span>
          <button v-if="large" class="float-btn danger-btn" @click="release(true)">急停 F8</button>
        </div>

        <div v-if="!readonly && !mine && session.roi" class="stage-float bottom-center roi-bar">
          <span class="mono">ROI {{ session.roi.join(', ') }}</span>
          <button class="float-btn primary-mini" @click="openDebug">
            <ScanSearch :size="13" />打开调试 / OCR
          </button>
          <button class="float-btn" aria-label="清除框选" @click="session.roi = null; session.hits = []">
            <X :size="13" />
          </button>
        </div>

        <div v-if="editor" class="editor-cover" role="status">
          <div>
            <strong>云端输入框挡住了游戏</strong>
            <span>{{ editor === 'filled' ? '有未提交的文字，取消后会丢失。' : '输入框为空，关闭后可继续操作游戏。' }}</span>
            <span v-if="status.recording">请先停止录制</span>
            <button v-else-if="mine || idle" :disabled="closingEditor" @click="cancelEditor">
              {{ editor === 'filled' ? '放弃文字并关闭' : '关闭云端输入框' }}
            </button>
            <span v-else>{{ status.active ? '请由接管页面关闭' : '等待当前操作结束' }}</span>
          </div>
        </div>

        <div v-if="!session.live" class="waiting">
          <VideoOff :size="22" />
          <span>等待新画面</span>
        </div>
      </div>
    </div>
  </section>
</template>
