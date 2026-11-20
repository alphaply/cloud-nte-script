import { computed, ref } from 'vue'
import { apiPath, shareId } from './api'

type HandoffState = { state: string; segment: string; reason: string; mine: boolean; occupied: boolean }
const initial = (): HandoffState => ({state:'unavailable', segment:'', reason:'', mine:false, occupied:false})

export function useHeistHandoff(runId: string) {
  const state = ref(initial()), connected = ref(false), disconnected = ref(false)
  const manual = computed(() => state.value.mine && state.value.state === 'paused')
  let socket: WebSocket | undefined, heartbeat: ReturnType<typeof setInterval> | undefined
  let retry: ReturnType<typeof setTimeout> | undefined, wanted = false
  const keys = new Set<string>()
  function send(action: string, data?: Record<string, unknown>) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({action, data}))
  }
  function input(type: string, values: Record<string, unknown> = {}) {
    if (manual.value) send('input', {type, ...values})
  }
  function release() {
    input('release')
    keys.clear()
    if (document.pointerLockElement) document.exitPointerLock()
  }
  function connect() {
    if (shareId || socket) return
    wanted = true
    const url = new URL(apiPath('/runs/'+runId+'/handoff'), location.href)
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = socket = new WebSocket(url)
    ws.onopen = () => { connected.value = true; disconnected.value = false }
    ws.onmessage = event => { state.value = JSON.parse(event.data) }
    ws.onclose = () => {
      if (socket !== ws) return
      socket = undefined
      disconnected.value = true
      connected.value = false
      state.value = initial()
      release()
      clearInterval(heartbeat)
      if (wanted) retry = setTimeout(connect, 1200)
    }
    heartbeat = setInterval(() => { if (state.value.mine) send('ping') }, 900)
  }
  function close() {
    wanted = false
    disconnected.value = false
    release()
    if (state.value.mine) send('drop')
    clearInterval(heartbeat)
    clearTimeout(retry)
    if (socket?.readyState !== WebSocket.CLOSED) socket?.close()
    socket = undefined
    connected.value = false
    state.value = initial()
  }
  function keyboard(event: KeyboardEvent) {
    if (!manual.value || event.metaKey || !/^(Key[A-Z]|Digit[0-9]|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Space|Escape|Tab|Enter|Arrow(Up|Down|Left|Right)|F[1-9])$/.test(event.code)) return
    event.preventDefault()
    if (event.type === 'keydown') {
      if (event.repeat || keys.has(event.code)) return
      keys.add(event.code)
      input('key_down', {key:event.code})
    } else if (keys.delete(event.code)) input('key_up', {key:event.code})
  }
  return {state, connected, disconnected, manual, connect, close, input, keyboard, release, send}
}
