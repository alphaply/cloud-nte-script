<script setup lang="ts">
import { onMounted,ref } from 'vue'
import { NButton,NInput,NInputNumber,NSwitch,NAlert,useMessage } from 'naive-ui'
import { api } from './api'
const emit=defineEmits<{saved:[]}>(), message=useMessage()
const access=ref<{enabled:boolean;startup_override:boolean|null;password_configured:boolean}>({enabled:false,startup_override:null,password_configured:false})
const execution=ref({concurrency:1,public_base_url:''}), capacity=ref<any>(null), password=ref(''),busy=ref(false)
onMounted(async()=>{try{[access.value,execution.value,capacity.value]=await Promise.all([api<typeof access.value>('/settings/access'),api<typeof execution.value>('/settings/execution'),api<any>('/system/resources')])}catch(e){message.error((e as Error).message)}})
async function saveAccess(){busy.value=true;try{access.value=await api('/settings/access','PUT',{enabled:access.value.enabled,...(password.value?{password:password.value}:{})});password.value='';emit('saved');message.success('访问设置已生效')}catch(e){message.error((e as Error).message)}finally{busy.value=false}}
async function saveExecution(){busy.value=true;try{execution.value=await api('/settings/execution','PUT',execution.value);emit('saved');message.success('执行设置已保存')}catch(e){message.error((e as Error).message)}finally{busy.value=false}}
</script>
<template>
  <section class="panel settings-section"><div class="section-title"><h2>访问与分享</h2><span class="subtle">默认直接进入</span></div>
    <div class="setting-row"><div><b>总管理口令</b><p>开启后，总管理入口需要口令；账号分享链接仍可直接访问对应账号。</p></div><NSwitch v-model:value="access.enabled" :disabled="access.startup_override!==null" aria-label="总管理口令"/></div>
    <NAlert v-if="access.startup_override!==null" type="info">开关由启动参数或环境变量指定。移除该覆盖后，可以在这里修改并保存。</NAlert>
    <label>设置或修改口令<NInput v-model:value="password" type="password" show-password-on="click" autocomplete="new-password" placeholder="8–256 个字符；不修改时留空"/></label>
    <p class="helper">总入口免口令时，访问该地址即可管理全部账号。公开部署需要账号隔离时，可在这里开启口令。</p>
    <NButton type="primary" :loading="busy" @click="saveAccess">保存访问设置</NButton>
  </section>
  <section class="panel settings-section"><div class="section-title"><h2>执行资源</h2><span class="subtle">按账号分配独立会话</span></div>
    <div class="resource-summary" v-if="capacity"><span>{{capacity.cpu_count}} 个可用逻辑 CPU</span><span>{{capacity.memory_available_gib}} / {{capacity.memory_total_gib}} GiB 可用内存</span><strong>建议 {{capacity.recommended}} 路</strong></div>
    <div class="setting-row"><label>同时运行账号数<NInputNumber v-model:value="execution.concurrency" :min="1" :max="8"/></label><NButton v-if="capacity" @click="execution.concurrency=capacity.recommended">应用建议值</NButton></div>
    <p class="helper">{{capacity?.basis}}。同一账号始终互斥；降低并发不会中断已经开始的任务。</p>
    <label>外部访问地址<NInput v-model:value="execution.public_base_url" placeholder="https://你的域名（留空使用当前站点地址）"/></label>
    <NButton type="primary" :loading="busy" @click="saveExecution">保存执行设置</NButton>
  </section>
</template>
<style scoped>.settings-section{margin-top:20px}.setting-row{display:flex;align-items:center;justify-content:space-between;gap:20px;margin:18px 0}.setting-row p{font-size:12px;color:#748297;margin-top:8px;line-height:1.7}.settings-section label{display:block;font-size:13px;margin:18px 0}.settings-section label .n-input,.settings-section label .n-input-number{margin-top:8px}.resource-summary{display:flex;gap:16px;flex-wrap:wrap;color:#6c7c92;font-size:13px;padding:16px;background:#f3f7fc;border-radius:8px}.resource-summary strong{color:#2563eb}</style>
