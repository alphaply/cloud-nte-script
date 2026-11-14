<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NButton, NInput, NAlert } from 'naive-ui'
import { normalizedPoint } from './api'
const props = defineProps<{ runId: string; editable: boolean }>()
const frame = ref(''), connected = ref(false), text = ref(''), error = ref('')
let socket: WebSocket | null = null
const connectionLabel = computed(() => connected.value ? '会话已连接' : '会话未连接')
function send(data: object) { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(data)) }
function close() { send({type:'release'}); socket?.close(); socket = null; connected.value = false; frame.value = ''; text.value = '' }
function connect() {
  close(); error.value = ''
  socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/v1/runs/${props.runId}/control`)
  socket.onopen = () => { connected.value = true }
  socket.onmessage = e => { const data = JSON.parse(e.data); if (data.type === 'frame') frame.value = 'data:image/jpeg;base64,' + data.data }
  socket.onclose = e => { connected.value = false; frame.value = ''; if (e.code !== 1000) error.value = '无法连接或会话已结束。任务需正在运行，且仅允许一个接管窗口。' }
  socket.onerror = () => { error.value = '连接失败，请确认任务正在运行' }
}
function click(event: MouseEvent) {
  if (!props.editable) return
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  send({type:'click', ...normalizedPoint(rect, event.clientX, event.clientY)})
}
function key(event: KeyboardEvent, down: boolean) {
  if (!props.editable || event.ctrlKey || event.metaKey || event.altKey) return
  event.preventDefault()
  if (event.key.length === 1) { if (down) send({type:'text',text:event.key}) }
  else if (['Backspace','Enter','Tab','Escape','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)) send({type:down?'key_down':'key_up',key:event.key})
}
function submitText() { if (text.value) send({type:'text',text:text.value}); text.value = '' }
watch(() => props.runId, close)
onBeforeUnmount(close)
</script>
<template>
  <div class="live-toolbar"><span><i :class="['dot', {online:connected}]" />{{ connectionLabel }}</span><NButton size="small" @click="connected ? close() : connect()">{{ connected ? '断开画面' : '连接实时画面' }}</NButton></div>
  <NAlert v-if="error" type="warning" style="margin-bottom:12px">{{ error }}</NAlert>
  <div class="live-frame" tabindex="0" aria-label="云游戏实时画面，点击后可输入" @keydown="key($event,true)" @keyup="key($event,false)" @blur="send({type:'release'})">
    <img v-if="frame" :src="frame" alt="当前云异环浏览器画面" @click="click" @dragstart.prevent>
    <div v-else class="frame-placeholder"><span>◈</span><p>连接后在这里显示浏览器画面</p><small>画面仅在接管期间传输，不保存验证码和输入内容</small></div>
  </div>
  <div v-if="editable && connected" class="input-row"><NInput v-model:value="text" type="password" show-password-on="click" placeholder="先点击网页输入框，再在此输入手机号或短信验证码" :maxlength="128" @keyup.enter="submitText"/><NButton @click="submitText">发送输入</NButton><NButton @click="send({type:'key_down',key:'Backspace'});send({type:'key_up',key:'Backspace'})">退格</NButton></div>
  <p class="helper">{{ editable ? '直接点击画面完成验证码；协议选项由你在原网页中选择。' : '此任务仅提供画面查看，避免人工输入与自动任务冲突。' }}</p>
</template>
