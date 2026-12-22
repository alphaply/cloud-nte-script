<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Crosshair, MousePointer2, Scan, VideoOff } from 'lucide-vue-next'
import OverlayLayer from './OverlayLayer.vue'
import { endpoint, mine, notice, readonly, release, request, session, take } from './wsClient'

const emit = defineEmits<{ pick: [x: number, y: number] }>()
const picture = ref<HTMLCanvasElement>()
const coord = ref('—')
const locked = ref(false)
let frames: WebSocket | undefined, next: Blob | undefined
let retry = 0, tick = 0, count = 0, last = 0, disposed = false, decoding = false
async function paint() {
  const canvas = picture.value!
  decoding = true
  try {
    while (next && !disposed) {
      const blob = next
      next = undefined
      const image = await createImageBitmap(blob)
      try {
        if (canvas.width !== image.width || canvas.height !== image.height) {
          canvas.width = image.width; canvas.height = image.height
          canvas.parentElement!.style.aspectRatio = `${image.width}/${image.height}`
        }
        canvas.getContext('2d', { alpha: false })!.drawImage(image, 0, 0)
        // Existing offline preview probes also read these intrinsic image properties.
        Object.assign(canvas, { naturalWidth: image.width, naturalHeight: image.height, complete: true })
        count++; last = performance.now(); session.live = true
      } finally { image.close() }
    }
  } catch { notice('画面解码失败，等待下一帧', true) }
  finally { decoding = false }
}
function stream() {
  frames = new WebSocket(endpoint('frames'))
  frames.onmessage = e => { next = e.data; if (!decoding) void paint() }
  frames.onclose = () => {
    session.live = false
    if (mine.value) release()
    if (!disposed) retry = window.setTimeout(stream, 1000)
  }
}

const keys = new Set<string>()
const buttons = ['left', 'middle', 'right']
let origin: [number, number]|undefined
function point(e: PointerEvent): [number, number] {
  const rect = picture.value!.getBoundingClientRect()
  const unit = (n: number) => +Math.min(1, Math.max(0, n)).toFixed(5)
  return [unit((e.clientX - rect.left) / rect.width), unit((e.clientY - rect.top) / rect.height)]
}
function input(type: string, fields: Record<string, unknown>) {
  if (!mine.value || (session.recordingBusy && type !== 'key_up' && type !== 'up')) return
  const id = session.lease, start = performance.now()
  const driving = session.status.recording && !session.status.demo
  if (driving && type !== 'move' && !/^(Key[WASD]|Space|ShiftLeft|ShiftRight)$/.test(String(fields.key))) return
  request(type, { ...fields, id }).then(ok => {
    if (session.lease !== id) return
    if (!ok || (driving && performance.now() - start > 150)) {
      release(); notice('输入失效或驾驶输入延迟超过 150 ms，已交还控制', true)
    }
  }).catch(e => { if (session.lease === id) release(); notice(e) })
}
function down(e: PointerEvent) {
  if (readonly || !buttons[e.button]) return
  e.preventDefault()
  const [x, y] = point(e)
  if (!locked.value) picture.value!.setPointerCapture(e.pointerId)
  if (mine.value) {
    ;(document.activeElement as HTMLElement)?.blur()
    input('down', { button: buttons[e.button], ...(!locked.value && { x, y }) })
  } else if (session.picking) {
    session.picking = false; emit('pick', x, y)
  } else {
    origin = [x, y]; session.roi = null; session.hits = []
  }
}
function up(e: PointerEvent) {
  origin = undefined
  const [x, y] = point(e)
  if (buttons[e.button]) input('up', { button: buttons[e.button], ...(!locked.value && { x, y }) })
}
let raf = 0, dx = 0, dy = 0, position: [number,number] | undefined
function flush() {
  cancelAnimationFrame(raf); raf = 0
  if (dx || dy) input('move', { dx, dy })
  if (position) input('point', { x: position[0], y: position[1] })
  dx = dy = 0; position = undefined
}
function move(e: PointerEvent) {
  const [x, y] = point(e)
  coord.value = `${x.toFixed(4)} / ${y.toFixed(4)}`
  if (mine.value) {
    if (locked.value) { dx += e.movementX; dy += e.movementY }
    else position = [x, y]
    raf ||= requestAnimationFrame(flush)
  } else if (origin) {
    const [a, b] = origin
    session.roi = [Math.min(x,a), Math.min(y,b), +Math.abs(a-x).toFixed(5), +Math.abs(b-y).toFixed(5)]
  }
}
function wheel(e: WheelEvent) {
  if (!mine.value) return
  e.preventDefault(); flush(); input('wheel', { dx: e.deltaX, dy: e.deltaY })
}
let escapeTimer = 0, escapeAt = -Infinity
function keyboard(e: KeyboardEvent) {
  if (readonly || e.repeat) return
  if (e.code === 'F8' || e.code === 'Escape') {
    if (e.type === 'keyup') return
    if (e.code === 'F8' || performance.now() - escapeAt < 350) {
      e.preventDefault(); clearTimeout(escapeTimer); escapeAt = -Infinity; release(true); return
    }
    escapeAt = performance.now()
    if (mine.value && !locked.value) {
      e.preventDefault()
      escapeTimer = window.setTimeout(() => {
        input('key_down', { key: 'Escape' }); input('key_up', { key: 'Escape' })
      }, 350)
    }
    return
  }
  if (!mine.value) return
  // A key already sent to the game must be released even if a text field gained focus.
  if (!keys.has(e.code) && (session.recordingBusy || (e.target instanceof HTMLElement && e.target.matches('input,textarea,select')))) return
  if (!/^(Key[A-Z]|Digit\d|(Shift|Control|Alt)(Left|Right)|Space|Tab|Enter|Arrow(Left|Right|Up|Down)|F([1-9]|1[0-2])|Backspace)$/.test(e.code)) return
  e.preventDefault()
  if (e.type === 'keydown') {
    keys.add(e.code); input('key_down', { key: e.code })
  } else if (keys.delete(e.code)) input('key_up', { key: e.code })
}
function blur() { if (mine.value || session.acquiring) release(session.acquiring) }
function lockChange() { locked.value = document.pointerLockElement === picture.value }
function lock() { picture.value?.requestPointerLock().catch(() => notice('鼠标锁定失败，请再次点击', true)) }
watch(mine, active => {
  origin = undefined
  if (!active) {
    keys.clear(); clearTimeout(escapeTimer); flush()
    if (locked.value) document.exitPointerLock()
  }
})
onMounted(() => {
  stream()
  tick = window.setInterval(() => {
    session.fps = count; count = 0
    if (last && performance.now() - last > 1800) { session.live = false; if (mine.value) release() }
  }, 1000)
  if (readonly) return
  document.addEventListener('pointerlockchange', lockChange)
  window.addEventListener('keydown', keyboard, true); window.addEventListener('keyup', keyboard, true)
  window.addEventListener('blur', blur); window.addEventListener('pagehide', blur)
})
onBeforeUnmount(() => {
  disposed = true; clearTimeout(retry); clearInterval(tick); clearTimeout(escapeTimer); cancelAnimationFrame(raf)
  frames?.close(); document.removeEventListener('pointerlockchange', lockChange)
  window.removeEventListener('keydown', keyboard, true); window.removeEventListener('keyup', keyboard, true)
  window.removeEventListener('blur', blur); window.removeEventListener('pagehide', blur)
})
</script>

<template>
  <section class="stage" :class="{ controlling: mine }">
    <div class="viewport">
      <div class="picture-wrap">
        <canvas id="picture" ref="picture" aria-label="游戏实时画面" @contextmenu.prevent
          @pointerdown="flush(); down($event)" @pointerup="flush(); up($event)" @pointermove="move"
          @pointercancel="blur" @wheel="wheel" />
        <OverlayLayer />
        <div v-if="!session.live" class="waiting"><VideoOff :size="22" />等待新画面</div>
      </div>
    </div>
    <footer>
      <template v-if="!readonly">
        <button class="primary" :disabled="!session.connected || session.acquiring || (!mine && (!session.status.ready || !session.live))" @click="take">
          <MousePointer2 :size="16" />{{ mine ? '交还控制 (F8)' : session.status.active ? '请求接管' : '接管键鼠' }}
        </button>
        <button v-if="mine" @click="lock"><Crosshair :size="16" />{{ locked ? 'Esc 退出转向' : '鼠标转向' }}</button>
        <span v-if="mine && session.status.take_request" class="warn">{{ session.status.take_request.slice(0, 6) }} 请求接管</span>
        <span v-else class="hint">{{ mine ? '切出窗口将交还控制' : session.picking ? '点击画面追加坐标' : '拖动框选 ROI · 不发送输入' }}</span>
      </template>
      <span v-else>只读观看 · 键鼠不会传给游戏</span>
      <code class="coords"><Scan :size="15" />{{ coord }}</code>
    </footer>
  </section>
</template>
