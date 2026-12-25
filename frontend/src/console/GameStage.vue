<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Activity, Crosshair, Gamepad2, Maximize2, Minimize2, MonitorPlay, Scan, Smartphone, VideoOff } from 'lucide-vue-next'
import OverlayLayer from './OverlayLayer.vue'
import { diffMouseButtons, INDEX_TO_BUTTON, maskAfterDown, maskAfterUp } from './pointerButtons'
import { endpoint, idle, mine, notice, phases, readonly, release, request, session, take, toolLabels } from './wsClient'

const emit = defineEmits<{ pick: [x: number, y: number] }>()
const picture = ref<HTMLCanvasElement>()
const coord = ref('—')
const locked = ref(false)
const stage = ref<HTMLElement>(), large = ref(false)
const status = computed(() => session.status)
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
const lastResult = computed(() => [...session.messages].reverse().find(m => m.tool_result || m.kind === 'reply'))
const activity = computed(() => {
  if (!session.connected) return '连接中断，等待重连'
  if (mine.value) return '键鼠已接管，按 F8 交还控制'
  if (status.value.active) return '其他页面正在操控游戏'
  if (!status.value.ready) return session.logs.at(-1)?.message || '等待游戏连接'
  if (status.value.agent?.running && progress.value) return [
    phases[progress.value.phase],
    toolLabels[action.value] || action.value,
  ].filter(Boolean).join(' · ')
  if (status.value.agent_paused) return 'Agent 已暂停，核对现场后可继续'
  if (status.value.parked_in_menu) return '手机菜单已打开，收起后可让 Agent 帮你探索'
  if (status.value.running) return session.logs.at(-1)?.message || status.value.label
  if (status.value.message?.startsWith('Agent')) return status.value.message
  return lastResult.value?.text || '安全观看中，点击画面不会向游戏发送输入'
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
let pressedMask = 0
let origin: [number, number]|undefined
function point(e: PointerEvent): [number, number] {
  const rect = picture.value!.getBoundingClientRect()
  const unit = (n: number) => +Math.min(1, Math.max(0, n)).toFixed(5)
  return [unit((e.clientX - rect.left) / rect.width), unit((e.clientY - rect.top) / rect.height)]
}
function input(type: string, fields: Record<string, unknown>) {
  if (!mine.value || ((session.recordingBusy || editor.value) && type !== 'key_up' && type !== 'up')) return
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
function syncButtons(nextMask: number, x: number, y: number) {
  const changes = diffMouseButtons(pressedMask, nextMask)
  pressedMask = nextMask & 7
  for (const change of changes) {
    input(change.type, { button: change.button, ...(!locked.value && { x, y }) })
  }
}
function down(e: PointerEvent) {
  if (readonly || !INDEX_TO_BUTTON[e.button]) return
  e.preventDefault()
  const [x, y] = point(e)
  if (!locked.value) picture.value!.setPointerCapture(e.pointerId)
  if (mine.value) {
    ;(document.activeElement as HTMLElement)?.blur()
    syncButtons(maskAfterDown(pressedMask, e.button, e.buttons), x, y)
  } else if (session.picking) {
    session.picking = false; emit('pick', x, y)
  } else {
    origin = [x, y]; session.roi = null; session.hits = []
  }
}
function up(e: PointerEvent) {
  origin = undefined
  const [x, y] = point(e)
  const button = INDEX_TO_BUTTON[e.button]
  if (!mine.value) return
  if (pressedMask) {
    syncButtons(maskAfterUp(pressedMask, e.button, e.buttons), x, y)
  } else if (button) {
    input('up', { button, ...(!locked.value && { x, y }) })
  }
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
    const nextMask = e.buttons & 7
    if (pressedMask && nextMask !== pressedMask) {
      if (locked.value) { dx += e.movementX; dy += e.movementY }
      else position = [x, y]
      flush()
      syncButtons(nextMask, x, y)
      return
    }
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
    if (mine.value && !locked.value && !editor.value) {
      e.preventDefault()
      escapeTimer = window.setTimeout(() => {
        input('key_down', { key: 'Escape' }); input('key_up', { key: 'Escape' })
      }, 350)
    }
    return
  }
  if (!mine.value) return
  // A key already sent to the game must be released even if a text field gained focus.
  if (!keys.has(e.code) && (editor.value || session.recordingBusy || (e.target instanceof HTMLElement && e.target.matches('input,textarea,select')))) return
  if (!/^(Key[A-Z]|Digit\d|(Shift|Control|Alt)(Left|Right)|Space|Tab|Enter|Arrow(Left|Right|Up|Down)|F([1-9]|1[0-2])|Backspace)$/.test(e.code)) return
  e.preventDefault()
  if (e.type === 'keydown') {
    keys.add(e.code); input('key_down', { key: e.code })
  } else if (keys.delete(e.code)) input('key_up', { key: e.code })
}
function blur() { if (mine.value || session.acquiring) release(session.acquiring) }
function lockChange() { locked.value = document.pointerLockElement === picture.value }
function lock() { picture.value?.requestPointerLock().catch(() => notice('鼠标锁定失败，请再次点击', true)) }
watch(editor, visible => {
  if (!visible) return
  clearTimeout(escapeTimer)
  if (locked.value) document.exitPointerLock()
})
watch(mine, active => {
  origin = undefined
  if (!active) {
    keys.clear(); pressedMask = 0; clearTimeout(escapeTimer); flush()
    if (locked.value) document.exitPointerLock()
  }
})
onMounted(() => {
  stream()
  document.addEventListener('fullscreenchange', screenChange)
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
  document.removeEventListener('fullscreenchange', screenChange)
  disposed = true; clearTimeout(retry); clearInterval(tick); clearTimeout(escapeTimer); cancelAnimationFrame(raf)
  frames?.close(); document.removeEventListener('pointerlockchange', lockChange)
  window.removeEventListener('keydown', keyboard, true); window.removeEventListener('keyup', keyboard, true)
  window.removeEventListener('blur', blur); window.removeEventListener('pagehide', blur)
})
</script>

<template>
  <section ref="stage" class="stage" :class="{ controlling: mine }">
    <div class="stage-heading row">
      <MonitorPlay :size="17" /><strong>游戏画面</strong>
      <span id="status" :class="{live:session.live}"><i class="dot" :class="{online:session.live}" />{{ session.live ? (session.fps ? `实时 · ${session.fps} FPS` : '实时') : '等待视频' }}</span>
      <span class="spacer"/>
      <code class="coords"><Crosshair :size="13" />{{ coord }}</code>
      <button v-if="!readonly" class="icon quiet" :aria-label="large ? '退出全屏' : '画面全屏'" @click="toggleScreen">
        <Minimize2 v-if="large" :size="16"/><Maximize2 v-else :size="16"/>
      </button>
    </div>
    <div class="viewport">
      <div class="picture-wrap">
        <canvas id="picture" ref="picture" aria-label="游戏实时画面" @contextmenu.prevent
          @pointerdown="flush(); down($event)" @pointerup="flush(); up($event)" @pointermove="move"
          @pointercancel="blur" @wheel="wheel" />
        <OverlayLayer />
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
        <div v-if="!session.live" class="waiting"><VideoOff :size="22" />等待新画面</div>
      </div>
    </div>
    <footer>
      <template v-if="!readonly">
        <div class="activity flex" aria-live="polite">
          <span class="progress-step">
            <Activity :size="15"/>
            {{ progress ? '第 ' + progress.step + (status.agent_max_steps == null ? '' : ' / ' + status.agent_max_steps) + ' 步' : '当前状态' }}
            <small v-if="progress?.model_ms != null">模型 {{ (progress.model_ms/1000).toFixed(1) }} 秒</small>
          </span>
          <span class="ellipsis" :title="activity">{{ session.picking ? '点击画面追加坐标' : activity }}</span>
        </div>
        <button v-if="status.parked_in_menu" :disabled="!idle" @click="unpark"><Smartphone :size="15"/>收起手机</button>
        <button class="primary" :disabled="!session.connected || session.acquiring || (!mine && (!session.status.ready || !session.live))" @click="take">
          <Gamepad2 :size="16" />{{ mine ? '交还控制 (F8)' : session.status.active ? '请求接管' : '接管键鼠' }}
        </button>
        <button v-if="mine" @click="lock"><Crosshair :size="16" />{{ locked ? 'Esc 退出转向' : '鼠标转向' }}</button>
        <span v-if="mine && session.status.take_request" class="warn">{{ session.status.take_request.slice(0, 6) }} 请求接管</span>
        <button v-if="large" class="danger" @click="release(true)">急停 F8</button>
      </template>
      <span v-else>只读观看 · 键鼠不会传给游戏</span>
    </footer>
  </section>
</template>
