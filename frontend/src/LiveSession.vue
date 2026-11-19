<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NInput, NAlert } from 'naive-ui'
import { normalizedPoint, browserPoint, apiPath } from './api'
const props = defineProps<{ runId: string; editable: boolean; autoView?: boolean }>()
const frame = ref(''), connected = ref(false), text = ref(''), error = ref('')
const focused = ref(true), region = ref({x:0,y:0,width:1920,height:1080}), viewport = ref({width:1920,height:1080})
let dragRegion = {...region.value}
let socket: WebSocket | null = null
let dragging = false, lastMove = 0
const connectionLabel = computed(() => connected.value ? '会话已连接' : '会话未连接')
function send(data: object) { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(data)) }
function close() { release(); socket?.close(); socket = null; connected.value = false; frame.value = ''; text.value = '' }
function connect() {
  close(); error.value = ''
  const connection = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${apiPath(`/runs/${props.runId}/control`)}`)
  socket = connection
  connection.onopen = () => {
    if (socket !== connection) return
    connected.value = true
    send({type:'frame',focus_login:focused.value})
  }
  connection.onmessage = e => {
    if (socket !== connection) return
    const data = JSON.parse(e.data)
    if (data.type !== 'frame') return
    frame.value = 'data:image/jpeg;base64,' + data.data
    viewport.value = {width:data.width,height:data.height}
    region.value = data.region || {x:0,y:0,...viewport.value}
  }
  connection.onclose = e => {
    if (socket !== connection) return
    connected.value = false
    frame.value = ''
    if (e.code !== 1000) error.value = '无法连接或会话已结束。任务需正在运行，且仅允许一个接管窗口。'
  }
  connection.onerror = () => { if (socket === connection) error.value = '连接失败，请确认任务正在运行' }
}
function pointer(event: PointerEvent, phase: 'down'|'move'|'up') {
  if (!props.editable) return
  const target=event.currentTarget as HTMLElement
  if(phase==='down') {
    if(event.button!==0) return
    dragging=true;lastMove=performance.now();target.setPointerCapture(event.pointerId)
    dragRegion={...region.value}
    target.closest<HTMLElement>('.live-frame')?.focus()
  } else if(!dragging) return
  if(phase==='move') {if(performance.now()-lastMove<40)return;lastMove=performance.now()}
  event.preventDefault()
  const rect=target.getBoundingClientRect()
  send({type:'pointer_'+phase,...browserPoint(normalizedPoint(rect,event.clientX,event.clientY),dragRegion,viewport.value)})
  if(phase==='up') {dragging=false;if(target.hasPointerCapture(event.pointerId))target.releasePointerCapture(event.pointerId)}
}
function release(){dragging=false;if(props.editable)send({type:'release'})}
function toggleFocus(){focused.value=!focused.value;release();send({type:'frame',focus_login:focused.value})}
function key(event: KeyboardEvent, down: boolean) {
  if (!props.editable || event.ctrlKey || event.metaKey || event.altKey) return
  event.preventDefault()
  if (event.key.length === 1) { if (down) send({type:'text',text:event.key}) }
  else if (['Backspace','Enter','Tab','Escape','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)) send({type:down?'key_down':'key_up',key:event.key})
}
function submitText() { if (text.value) send({type:'text',text:text.value}); text.value = '' }
watch(() => props.runId, () => { if (props.editable || props.autoView) connect(); else close() })
onMounted(()=>{if(props.editable || props.autoView)connect()})
onBeforeUnmount(close)
</script>
<template>
  <div class="live-toolbar"><span><i :class="['dot', {online:connected}]" />{{ connectionLabel }}</span><NButton v-if="editable && connected" size="small" @click="toggleFocus">{{focused?'查看完整页面':'聚焦验证区域'}}</NButton><NButton size="small" @click="connected ? close() : connect()">{{ connected ? '断开画面' : '连接实时画面' }}</NButton></div>
  <NAlert v-if="error" type="warning" style="margin-bottom:12px">{{ error }}</NAlert>
  <div class="live-frame" tabindex="0" :aria-label="editable ? '云游戏实时画面，点击后可输入' : '云游戏实时画面，只读观看'" @keydown="key($event,true)" @keyup="key($event,false)" @blur="release">
    <img v-if="frame" :src="frame" alt="当前云异环浏览器画面" style="touch-action:none;user-select:none" @pointerdown="pointer($event,'down')" @pointermove="pointer($event,'move')" @pointerup="pointer($event,'up')" @pointercancel="release" @dragstart.prevent>
    <div v-else class="frame-placeholder"><p>{{ connected ? '等待云游戏画面' : '连接后在这里显示云游戏画面' }}</p><small v-if="editable">画面仅在接管期间传输，不保存验证码和输入内容</small></div>
  </div>
  <div v-if="editable && connected" class="input-row"><NInput v-model:value="text" type="password" show-password-on="click" placeholder="先点击网页输入框，再在此输入手机号或短信验证码" :maxlength="128" @keyup.enter="submitText"/><NButton @click="submitText">发送输入</NButton><NButton @click="send({type:'key_down',key:'Backspace'});send({type:'key_up',key:'Backspace'})">退格</NButton></div>
  <p class="helper">{{ editable ? '支持鼠标或手指拖动滑块；自动聚焦验证区域。协议选项由你在原网页中选择。' : '此任务仅提供画面查看，避免人工输入与自动任务冲突。' }}</p>
</template>
<style scoped>
.live-toolbar{flex-wrap:wrap;gap:8px}.live-frame:has(img){aspect-ratio:auto;min-height:0}.live-frame img{display:block;width:auto;max-width:100%;height:auto;max-height:70vh;margin:auto;object-fit:contain}
@media(max-width:600px){.input-row{flex-wrap:wrap}.input-row .n-input{flex-basis:100%}}
</style>
