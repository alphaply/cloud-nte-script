<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NInput, NAlert } from 'naive-ui'
import { normalizedPoint, browserPoint, apiPath } from './api'

const props = defineProps<{ runId:string; editable:boolean; autoView?:boolean; gameMode?:boolean }>()
const screen = ref<HTMLCanvasElement>(), expanded = ref(false), displayed = ref(false)
const connected = ref(false), text = ref(''), error = ref(''), fps = ref(0)
const focused = ref(!props.gameMode), ready = ref(!props.gameMode)
const canInput = computed(()=>props.editable && connected.value && ready.value && displayed.value)
type Rect = {x:number;y:number;width:number;height:number}
type Size = {width:number;height:number}
type Frame = {blob:Blob; viewport:Size; region:Rect; cropped:boolean}
let viewport:Size={width:1920,height:1080}, region:Rect={x:0,y:0,...viewport}
let shownView=viewport, shownRegion=region, dragRegion=region, dragView=viewport
let socket:WebSocket|null=null, pending:Frame|null=null, decoding=false, dragging=false
let moved=0, frames=0, measured=0, dx=0, dy=0
const held=new Set<string>()
function send(data:object){if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify(data))}
function release(){
  dragging=false;held.clear();dx=dy=0
  if(props.editable)send({type:'release'})
  if(document.pointerLockElement===screen.value)document.exitPointerLock()
}
function close(){
  release();socket?.close();socket=null;pending=null
  connected.value=displayed.value=false;text.value='';ready.value=!props.gameMode
}
async function paint() {
  if(decoding)return
  decoding=true
  try {
    while(pending){
      const frame:Frame=pending, owner=socket
      pending=null
      const bitmap=await createImageBitmap(frame.blob)
      try{
        const canvas=screen.value
        if(!canvas || socket!==owner)continue
        const view=frame.viewport, r=dragging?dragRegion:frame.region
        const sx=frame.cropped?0:r.x*bitmap.width/view.width, sy=frame.cropped?0:r.y*bitmap.height/view.height
        const w=frame.cropped?bitmap.width:Math.max(1,Math.round(r.width*bitmap.width/view.width))
        const h=frame.cropped?bitmap.height:Math.max(1,Math.round(r.height*bitmap.height/view.height))
        if(canvas.width!==w || canvas.height!==h){canvas.width=w;canvas.height=h}
        canvas.style.setProperty('--ratio',String(w/h))
        canvas.getContext('2d')!.drawImage(bitmap,sx,sy,w,h,0,0,w,h)
        shownView=view;shownRegion=r;displayed.value=true
        frames++
        const now=performance.now()
        if(now-measured>=1000){fps.value=Math.round(frames*1000/(now-measured));frames=0;measured=now}
      }finally{bitmap.close()}
    }
  }catch{error.value='画面解码暂时中断，正在等待下一帧'}finally{decoding=false}
}
function connect(){
  close();error.value='';frames=0;measured=performance.now()
  const ws=socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}${apiPath('/runs/'+props.runId+'/control')}`)
  ws.onopen=()=>{if(socket===ws){connected.value=true;send({type:'frame',focus_login:focused.value})}}
  ws.onmessage=e=>{
    if(socket!==ws)return
    if(e.data instanceof Blob){pending={blob:e.data,viewport,region,cropped:false};void paint();return}
    const data=JSON.parse(e.data)
    if(data.type!=='view_geometry' && data.type!=='frame')return
    viewport={width:data.width,height:data.height};region=data.region||{x:0,y:0,...viewport}
    if(data.type==='view_geometry'){ready.value=!!data.ready;return}
    // Older managers send the already cropped JPEG.
    const bytes=Uint8Array.from(atob(data.data),c=>c.charCodeAt(0))
    pending={blob:new Blob([bytes],{type:'image/jpeg'}),viewport,region,cropped:true};void paint()
  }
  ws.onclose=e=>{if(socket!==ws)return;socket=null;connected.value=false;displayed.value=false;held.clear();if(e.code!==1000)error.value='会话已断开或正由其他窗口使用'}
  ws.onerror=()=>{if(socket===ws)error.value='控制连接未建立'}
}
function pointer(event:PointerEvent, phase:'down'|'move'|'up'){
  if(!canInput.value || event.button>0 && phase!=='move')return
  const target=screen.value!
  if(phase==='down'){target.focus({preventScroll:true});target.setPointerCapture(event.pointerId);dragging=true;dragRegion=shownRegion;dragView=shownView}
  if(phase==='move'){
    if(!dragging && !props.gameMode)return
    const locked=document.pointerLockElement===target
    if(locked){dx+=event.movementX;dy+=event.movementY}
    if(performance.now()-moved<20)return
    moved=performance.now()
    if(locked){send({type:'move',dx:clamp(dx),dy:clamp(dy)});dx=dy=0;return}
  }
  event.preventDefault()
  const point=normalizedPoint(target.getBoundingClientRect(),event.clientX,event.clientY)
  send({type:'pointer_'+phase,...browserPoint(point,dragging?dragRegion:shownRegion,dragging?dragView:shownView)})
  if(phase==='up'){dragging=false;if(target.hasPointerCapture(event.pointerId))target.releasePointerCapture(event.pointerId)}
}
function clamp(n:number){return Math.max(-1000,Math.min(1000,n))}
function wheel(e:WheelEvent){if(canInput.value && props.gameMode){e.preventDefault();send({type:'wheel',dx:clamp(e.deltaX),dy:clamp(e.deltaY)})}}
function key(e:KeyboardEvent,down:boolean){
  if(!canInput.value || e.metaKey)return
  if(props.gameMode){
    if(!/^(Key[A-Z]|Digit[0-9]|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Space|Escape|Tab|Enter|Arrow(Up|Down|Left|Right)|F[1-9])$/.test(e.code))return
    e.preventDefault()
    if(down){if(held.has(e.code))return;held.add(e.code)}
    else if(!held.delete(e.code))return
    send({type:down?'key_down':'key_up',key:e.code})
  }else{
    if(e.ctrlKey || e.altKey)return
    e.preventDefault()
    if(e.key.length===1){if(down)send({type:'text',text:e.key})}
    else if(['Backspace','Enter','Tab','Escape','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))send({type:down?'key_down':'key_up',key:e.key})
  }
}
function toggleFocus(){focused.value=!focused.value;release();send({type:'frame',focus_login:focused.value})}
function submitText(){if(canInput.value && text.value){send({type:'text',text:text.value});text.value=''}}
async function enlarge(){release();expanded.value=!expanded.value;await nextTick();screen.value?.focus()}
async function camera(){try{screen.value?.focus();await screen.value?.requestPointerLock()}catch{error.value='未取得鼠标转向'}}
watch(()=>props.runId,()=>{if(props.editable||props.autoView)connect();else close()})
onMounted(()=>{window.addEventListener('blur',release);if(props.editable||props.autoView)connect()})
onBeforeUnmount(()=>{window.removeEventListener('blur',release);close()})
</script>
<template><Teleport to="body" :disabled="!expanded"><section :class="{'expanded-session':expanded}">
  <div class="live-toolbar"><span>{{ connected?(canInput?'可操控':'只读观看'):(socket?'正在连接':'会话未连接') }}<template v-if="displayed"> · {{fps}} 帧/秒</template></span>
    <NButton v-if="!gameMode && editable && connected" size="small" @click="toggleFocus">{{focused?'查看完整页面':'聚焦验证区域'}}</NButton>
    <NButton v-if="gameMode && canInput" size="small" @click="camera">鼠标转向</NButton>
    <NButton size="small" @click="enlarge">{{expanded?'收起画面':'放大画面'}}</NButton>
    <NButton size="small" @click="connected?close():connect()">{{connected?'断开画面':'连接实时画面'}}</NButton></div>
  <NAlert v-if="error" type="warning">{{error}}</NAlert>
  <div class="session-frame">
    <canvas ref="screen" v-show="displayed" tabindex="0" aria-label="云游戏实时画面，点击后可输入"
      @keydown="key($event,true)" @keyup="key($event,false)" @blur="release" @contextmenu.prevent
      @pointerdown="pointer($event,'down')" @pointermove="pointer($event,'move')" @pointerup="pointer($event,'up')" @pointercancel="release" @wheel="wheel"></canvas>
    <p v-if="!displayed">{{connected?'等待云游戏画面':'连接后显示云游戏画面'}}</p></div>
  <div v-if="editable && connected && !gameMode" class="input-row"><NInput v-model:value="text" type="password" show-password-on="click" placeholder="手机号或短信验证码" :maxlength="128" @keyup.enter="submitText"/><NButton @click="submitText">发送输入</NButton></div>
  <p class="helper">{{gameMode?(ready?'点击画面控制角色。断开 15 秒后自动退出云游戏。':'正在打开云游戏，到达后即可操作。'):'可用鼠标或手指拖动滑块，验证码由你手动完成。'}}</p>
</section></Teleport></template>
<style scoped>
.live-toolbar{flex-wrap:wrap;gap:8px}.session-frame{background:#141a25;color:#dae3eb;display:grid;place-items:center;min-height:120px}
canvas{display:block;width:auto;max-width:100%;height:auto;max-height:70vh;touch-action:none}.expanded-session{position:fixed;inset:0;z-index:9999;display:flex;flex-direction:column;background:#f4f6f8;padding:12px}
.expanded-session .session-frame{flex:1;min-height:0;container-type:size}.expanded-session canvas{width:min(100cqw,calc(100cqh * var(--ratio,1.77778)));max-height:none}
@media(max-width:600px){.input-row{flex-wrap:wrap}.input-row .n-input{flex-basis:100%}}
</style>
