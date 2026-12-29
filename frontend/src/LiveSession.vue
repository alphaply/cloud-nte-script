<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NInput, NAlert, NTag } from 'naive-ui'
import { normalizedPoint, browserPoint, apiPath } from './api'
import { isKeepaliveMessage } from './console/frameHealth'

const props = defineProps<{ runId: string; editable: boolean; autoView?: boolean; gameMode?: boolean }>()
const screen = ref<HTMLCanvasElement>()
const expanded = ref(false)
const displayed = ref(false)
const stale = ref(false)
const connected = ref(false)
const disconnected = ref(false)
const text = ref('')
const error = ref('')
const lockNotice = ref('')
const fps = ref(0)
const locked = ref(false)
const focused = ref(!props.gameMode)
const ready = ref(!props.gameMode)
const canInput = computed(() => props.editable && connected.value && ready.value && displayed.value && !stale.value)
const canLockMouse = computed(() => !!props.gameMode && canInput.value)

type Rect = { x: number; y: number; width: number; height: number }
type Size = { width: number; height: number }
type Frame = { blob: Blob; viewport: Size; region: Rect; cropped: boolean }
let viewport: Size = { width: 1920, height: 1080 }
let region: Rect = { x: 0, y: 0, ...viewport }
let shownView = viewport
let shownRegion = region
let dragRegion = region
let dragView = viewport
let socket: WebSocket | null = null
let reconnect: ReturnType<typeof setTimeout> | undefined
let frameTimer: ReturnType<typeof setTimeout> | undefined
let pending: Frame | null = null
let decoding = false
let dragging = false
let moved = 0
let frames = 0
let measured = 0
let dx = 0
let dy = 0
const held = new Set<string>()

function send(data: object) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(data))
}
function release() {
  dragging = false
  held.clear()
  dx = dy = 0
  if (props.editable) send({ type: 'release' })
  if (document.pointerLockElement && document.pointerLockElement === screen.value) {
    document.exitPointerLock()
  }
  locked.value = false
}
function frameReceived() {
  clearTimeout(frameTimer)
  stale.value = false
  if (props.editable) frameTimer = setTimeout(() => { stale.value = true }, 4000)
}
function close() {
  clearTimeout(reconnect)
  clearTimeout(frameTimer)
  stale.value = false
  release()
  socket?.close()
  socket = null
  pending = null
  connected.value = displayed.value = false
  text.value = ''
  ready.value = !props.gameMode
}
async function paint() {
  if (decoding) return
  decoding = true
  try {
    while (pending) {
      const frame: Frame = pending
      const owner = socket
      pending = null
      const bitmap = await createImageBitmap(frame.blob)
      try {
        const canvas = screen.value
        if (!canvas || socket !== owner) continue
        const view = frame.viewport
        const r = dragging ? dragRegion : frame.region
        const sx = frame.cropped ? 0 : (r.x * bitmap.width) / view.width
        const sy = frame.cropped ? 0 : (r.y * bitmap.height) / view.height
        const w = frame.cropped ? bitmap.width : Math.max(1, Math.round((r.width * bitmap.width) / view.width))
        const h = frame.cropped ? bitmap.height : Math.max(1, Math.round((r.height * bitmap.height) / view.height))
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w
          canvas.height = h
        }
        canvas.style.setProperty('--ratio', String(w / h))
        canvas.getContext('2d')!.drawImage(bitmap, sx, sy, w, h, 0, 0, w, h)
        shownView = view
        shownRegion = r
        frameReceived()
        displayed.value = true
        frames++
        const now = performance.now()
        if (now - measured >= 1000) {
          fps.value = Math.round((frames * 1000) / (now - measured))
          frames = 0
          measured = now
        }
      } finally {
        bitmap.close()
      }
    }
  } catch {
    error.value = '画面解码暂时中断，正在等待下一帧'
  } finally {
    decoding = false
  }
}
function connect(attempt = 0) {
  close()
  error.value = ''
  disconnected.value = false
  frames = 0
  measured = performance.now()
  const ws = (socket = new WebSocket(
    `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${apiPath('/runs/' + props.runId + '/control')}`
  ))
  ws.onopen = () => {
    if (socket === ws) {
      connected.value = true
      disconnected.value = false
      send({ type: 'frame', focus_login: focused.value })
    }
  }
  ws.onmessage = e => {
    if (socket !== ws) return
    if (e.data instanceof Blob) {
      attempt = 0
      pending = { blob: e.data, viewport, region, cropped: false }
      void paint()
      return
    }
    if (isKeepaliveMessage(e.data)) {
      frameReceived()
      return
    }
    const data = JSON.parse(e.data)
    if (data.type !== 'view_geometry' && data.type !== 'frame') return
    viewport = { width: data.width, height: data.height }
    region = data.region || { x: 0, y: 0, ...viewport }
    if (data.type === 'view_geometry') {
      ready.value = !!data.ready
      return
    }
    const bytes = Uint8Array.from(atob(data.data), c => c.charCodeAt(0))
    pending = { blob: new Blob([bytes], { type: 'image/jpeg' }), viewport, region, cropped: true }
    void paint()
  }
  ws.onclose = e => {
    if (socket !== ws) return
    socket = null
    clearTimeout(frameTimer)
    stale.value = false
    connected.value = false
    disconnected.value = true
    displayed.value = false
    release()
    if (e.code === 1006 && attempt < 2) {
      error.value = '画面连接中断，正在重连'
      reconnect = setTimeout(() => connect(attempt + 1), (attempt + 1) * 1500)
    } else {
      const reasons: Record<number, string> = {
        1000: '', 1008: '登录或授权已失效，请刷新页面',
        1011: '浏览器未返回实时画面，请查看执行日志后重连',
        1013: '执行进程暂时无法接收指令，请稍后重连',
        4404: '当前任务已结束或执行进程不可用，请查看执行日志',
        4409: '其他窗口正在使用此画面，请先在该窗口断开连接',
      }
      error.value = reasons[e.code] ?? '画面连接失败，请检查执行引擎状态后重连'
    }
  }
  ws.onerror = () => {
    if (socket === ws) error.value = '控制连接未建立'
  }
}
function pointer(event: PointerEvent, phase: 'down' | 'move' | 'up') {
  if (!canInput.value || (event.button > 0 && phase !== 'move')) return
  const target = screen.value!
  const isLocked = document.pointerLockElement === target
  if (phase === 'down') {
    target.focus({ preventScroll: true })
    if (!isLocked) {
      target.setPointerCapture(event.pointerId)
      dragging = true
      dragRegion = shownRegion
      dragView = shownView
    }
  }
  if (phase === 'move') {
    if (!dragging && !isLocked && !props.gameMode) return
    if (isLocked) {
      dx += event.movementX
      dy += event.movementY
      if (performance.now() - moved < 16) return
      moved = performance.now()
      if (dx || dy) {
        send({ type: 'move', dx: clamp(dx), dy: clamp(dy) })
        dx = dy = 0
      }
      return
    }
    if (!dragging && !props.gameMode) return
    if (performance.now() - moved < 20) return
    moved = performance.now()
  }
  event.preventDefault()
  if (isLocked) {
    if (phase === 'down' || phase === 'up') {
      send({ type: 'pointer_' + phase, x: 0.5, y: 0.5 })
    }
    return
  }
  const point = normalizedPoint(target.getBoundingClientRect(), event.clientX, event.clientY)
  send({
    type: 'pointer_' + phase,
    ...browserPoint(point, dragging ? dragRegion : shownRegion, dragging ? dragView : shownView),
  })
  if (phase === 'up') {
    dragging = false
    if (target.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId)
  }
}
function clamp(n: number) {
  return Math.max(-1000, Math.min(1000, n))
}
function wheel(e: WheelEvent) {
  if (canInput.value && props.gameMode) {
    e.preventDefault()
    send({ type: 'wheel', dx: clamp(e.deltaX), dy: clamp(e.deltaY) })
  }
}
function key(e: KeyboardEvent, down: boolean) {
  if (!canInput.value || e.metaKey) return
  if (props.gameMode) {
    if (e.code === 'Escape' && document.pointerLockElement === screen.value) {
      return
    }
    if (!/^(Key[A-Z]|Digit[0-9]|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Space|Escape|Tab|Enter|Arrow(Up|Down|Left|Right)|F[1-9])$/.test(e.code)) return
    e.preventDefault()
    if (down) {
      if (held.has(e.code)) return
      held.add(e.code)
    } else if (!held.delete(e.code)) return
    send({ type: down ? 'key_down' : 'key_up', key: e.code })
  } else {
    if (e.ctrlKey || e.altKey) return
    e.preventDefault()
    if (e.key.length === 1) {
      if (down) send({ type: 'text', text: e.key })
    } else if (['Backspace', 'Enter', 'Tab', 'Escape', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) {
      send({ type: down ? 'key_down' : 'key_up', key: e.key })
    }
  }
}
function toggleFocus() {
  focused.value = !focused.value
  release()
  send({ type: 'frame', focus_login: focused.value })
}
function submitText() {
  if (canInput.value && text.value) {
    send({ type: 'text', text: text.value })
    text.value = ''
  }
}
async function enlarge() {
  release()
  expanded.value = !expanded.value
  await nextTick()
  screen.value?.focus()
}
async function toggleMouseLock() {
  if (!canLockMouse.value || !screen.value) return
  lockNotice.value = ''
  if (document.pointerLockElement === screen.value) {
    release()
    return
  }
  try {
    screen.value.focus({ preventScroll: true })
    await screen.value.requestPointerLock()
  } catch {
    locked.value = false
    lockNotice.value = '浏览器拒绝锁定鼠标，已保留普通光标模式'
  }
}
function onPointerLockChange() {
  const isMine = !!screen.value && document.pointerLockElement === screen.value
  if (locked.value && !isMine) {
    release()
  } else {
    locked.value = isMine
  }
}
function onPointerLockError() {
  locked.value = false
  lockNotice.value = '浏览器未授予鼠标锁定权限，已保留普通光标模式'
}
function onVisibilityChange() {
  if (document.hidden) release()
}
watch(() => props.runId, () => {
  if (props.editable || props.autoView) connect()
  else close()
})
watch(canInput, value => {
  if (!value) release()
})
onMounted(() => {
  window.addEventListener('blur', release)
  document.addEventListener('visibilitychange', onVisibilityChange)
  document.addEventListener('pointerlockchange', onPointerLockChange)
  document.addEventListener('pointerlockerror', onPointerLockError)
  if (props.editable || props.autoView) connect()
})
onBeforeUnmount(() => {
  window.removeEventListener('blur', release)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  document.removeEventListener('pointerlockchange', onPointerLockChange)
  document.removeEventListener('pointerlockerror', onPointerLockError)
  close()
})
</script>
<template>
  <Teleport to="body" :disabled="!expanded">
    <section class="console-video" :class="{ 'expanded-session': expanded }">
      <div class="live-toolbar">
        <div class="status-cluster">
          <NTag size="small" :bordered="false" :type="canInput ? 'success' : connected ? 'info' : disconnected ? 'error' : 'default'">
            {{ canInput ? (locked ? '锁定鼠标转向中' : '可操控') : connected ? (displayed ? '仅可观看' : '正在等待画面') : socket ? '连接中' : disconnected ? '已断线' : '未连接' }}
          </NTag>
          <span v-if="displayed" class="fps-chip">{{ fps }} FPS</span>
        </div>
        <div class="toolbar-actions">
          <NButton v-if="!gameMode && editable && connected" size="small" @click="toggleFocus">{{ focused ? '查看完整页面' : '聚焦验证区域' }}</NButton>
          <NButton v-if="canLockMouse" size="small" :type="locked ? 'warning' : 'primary'" secondary @click="toggleMouseLock">
            {{ locked ? '释放鼠标 (Esc)' : '锁定鼠标' }}
          </NButton>
          <NButton size="small" @click="enlarge">{{ expanded ? '收起画面' : '放大画面' }}</NButton>
          <NButton size="small" @click="connected ? close() : connect()">{{ connected ? '断开画面' : '连接画面' }}</NButton>
        </div>
      </div>
      <NAlert v-if="stale && displayed" type="warning" style="margin-bottom:10px">画面暂未更新，已暂停键鼠输入，等待新画面。</NAlert>
      <NAlert v-if="error" type="warning" style="margin-bottom:10px">{{ error }}</NAlert>
      <NAlert v-if="lockNotice" type="info" closable style="margin-bottom:10px" @close="lockNotice=''">{{ lockNotice }}</NAlert>
      <div class="session-frame">
        <canvas
          ref="screen"
          v-show="displayed"
          tabindex="0"
          aria-label="云游戏实时画面，点击后可输入"
          @keydown="key($event, true)"
          @keyup="key($event, false)"
          @blur="release"
          @contextmenu.prevent
          @pointerdown="pointer($event, 'down')"
          @pointermove="pointer($event, 'move')"
          @pointerup="pointer($event, 'up')"
          @pointercancel="release"
          @wheel="wheel"
        ></canvas>
        <p v-if="!displayed">{{ connected ? '等待云游戏画面…' : '连接后显示云游戏画面' }}</p>
      </div>
      <div v-if="editable && connected && !gameMode" class="input-row">
        <NInput v-model:value="text" type="password" show-password-on="click" placeholder="手机号或短信验证码" :maxlength="128" @keyup.enter="submitText"/>
        <NButton @click="submitText">发送输入</NButton>
      </div>
      <p class="helper" style="margin:10px 0 0">
        {{ gameMode ? (ready ? (locked ? '已锁定鼠标：移动视角不受边界限制，按 Esc 或点「释放鼠标」立即释放并恢复网页操作。' : '点击画面可操作角色和菜单；旋转视角可点「锁定鼠标」。断开 15 秒自动结束会话。') : '正在打开云游戏，到达后即可操作。') : '登录页与滑块验证码保留普通光标与绝对坐标，请直接拖动完成验证。' }}
      </p>
    </section>
  </Teleport>
</template>
<style scoped>
.console-video{width:100%}.live-toolbar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;margin-bottom:10px}.status-cluster,.toolbar-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.fps-chip{font-size:12px;color:#64748b;font-variant-numeric:tabular-nums}
.session-frame{background:#0f172a;color:#cbd5e1;display:grid;place-items:center;min-height:220px;border-radius:10px;border:1px solid #1e293b;overflow:hidden}
canvas{display:block;width:min(100%,calc(76vh * var(--ratio,1.77778)));max-width:100%;height:auto;touch-action:none;outline:none}
.expanded-session{position:fixed;inset:0;z-index:9999;display:flex;flex-direction:column;background:#0b1120;color:#e2e8f0;padding:14px}
.expanded-session .live-toolbar{background:#111827;padding:8px 12px;border-radius:8px;border:1px solid #1f2937}
.expanded-session .session-frame{flex:1;min-height:0;container-type:size}
.expanded-session canvas{width:min(100cqw,calc(100cqh * var(--ratio,1.77778)));max-height:none}
@media(max-width:600px){.input-row{flex-wrap:wrap}.input-row .n-input{flex-basis:100%}}
</style>
