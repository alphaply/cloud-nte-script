<script setup lang="ts">
import { ref,watch } from 'vue'
import { NButton,NInput,NTag,useMessage } from 'naive-ui'
import { api } from './api'
const props=defineProps<{accountId:string;name:string}>(), emit=defineEmits<{close:[]}>()
const link=ref<{url:string|null;enabled:boolean}>({url:null,enabled:false}),busy=ref(false),message=useMessage()
let revision=0
watch(()=>props.accountId,async id=>{const current=++revision;try{const data=await api<typeof link.value>(`/accounts/${id}/share`);if(current===revision)link.value=data}catch(e){message.error((e as Error).message)}},{immediate:true})
async function change(action:'create'|'revoke'|'rotate'){busy.value=true;const id=props.accountId;try{if(action!=='create')await api(`/accounts/${id}/share`,'DELETE');link.value=action==='revoke'?{url:null,enabled:false}:await api(`/accounts/${id}/share`,'POST');message.success(action==='revoke'?'链接及现有会话已撤销':'长期链接已生成')}catch(e){message.error((e as Error).message)}finally{busy.value=false}}
async function copy(){if(!link.value.url)return;try{await navigator.clipboard.writeText(link.value.url);message.success('链接已复制')}catch{message.info('请从下方文本框选中并复制链接')}}
</script>
<template><section class="panel share-panel"><div class="section-title"><h2>{{name}} · 账号分享</h2><NButton text @click="emit('close')">收起</NButton></div><p class="helper">保存此地址即可管理这个账号的任务、定时和执行记录。链接长期有效，重置或撤销后旧链接立即失效。</p><NTag :type="link.enabled?'success':'default'">{{link.enabled?'分享已启用':'分享未启用'}}</NTag><NInput v-if="link.url" :value="link.url" readonly type="textarea" :autosize="{minRows:2,maxRows:4}" aria-label="账号长期分享链接" style="margin:16px 0"/><div class="share-actions"><NButton v-if="!link.enabled" type="primary" :loading="busy" @click="change('create')">创建长期链接</NButton><template v-else><NButton type="primary" @click="copy">复制链接</NButton><NButton :loading="busy" @click="change('rotate')">重置链接</NButton><NButton type="error" secondary :loading="busy" @click="change('revoke')">撤销分享</NButton></template></div></section></template>
<style scoped>.share-panel{margin:20px 0}.share-actions{display:flex;flex-wrap:wrap;gap:12px;margin-top:18px}</style>
