<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ChevronDown, Info, TriangleAlert, X } from 'lucide-vue-next'
import { api } from './api'
import GuideLink from './GuideLink.vue'
import { noticeGuide, noticeKey, unreadNotices, type Notice, type NoticesView } from './playerCatalog'

const storageKey = 'cloud-nte:read-notices'
const notices = ref<Notice[]>([])
const dismissed = ref<string[]>([])
const expanded = ref(true)
const unread = computed(() => unreadNotices(notices.value, dismissed.value))
const current = computed(() => unread.value[0])
const guide = computed(() => noticeGuide(current.value?.guide_path))
let timer: ReturnType<typeof setInterval>
let firstSync: ReturnType<typeof setTimeout>
let loading = false
function dismiss() {
  if (!current.value) return
  dismissed.value = [...dismissed.value.slice(-63), noticeKey(current.value)]
  try { localStorage.setItem(storageKey, JSON.stringify(dismissed.value)) } catch { /* private mode */ }
  expanded.value = true
}
async function refresh() {
  if (loading || document.hidden) return
  loading = true
  try { notices.value = (await api<NoticesView>('/catalog/notices')).notices }
  catch { notices.value = notices.value.filter(n => Date.parse(n.ends_at) > Date.now()) }
  finally { loading = false }
}
onMounted(() => {
  try {
    const data = JSON.parse(localStorage.getItem(storageKey) || '[]')
    if (Array.isArray(data)) dismissed.value = data.filter(v => typeof v === 'string').slice(-64)
  } catch { /* a missing/corrupt read receipt must not hide notices */ }
  void refresh()
  firstSync = setTimeout(refresh, 10000)
  timer = setInterval(refresh, 60000)
  document.addEventListener('visibilitychange', refresh)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  clearTimeout(firstSync)
  document.removeEventListener('visibilitychange', refresh)
})
</script>

<template>
  <aside v-if="current" class="notice-bar" :class="current.level" aria-label="版本公告" aria-live="polite">
    <component :is="current.level === 'warning' ? TriangleAlert : Info" :size="18" aria-hidden="true"/>
    <div class="notice-copy">
      <button type="button" class="notice-title" :aria-expanded="expanded" @click="expanded = !expanded">
        <strong>{{ current.title }}</strong>
        <small v-if="unread.length > 1">还有 {{ unread.length - 1 }} 条</small>
        <ChevronDown :size="16" :class="{ expanded }" aria-hidden="true"/>
      </button>
      <div v-if="expanded" class="notice-detail">
        {{ current.message }}
        <GuideLink v-if="guide" :href="guide">查看详情</GuideLink>
      </div>
    </div>
    <button type="button" class="dismiss" aria-label="标为已读并关闭" title="标为已读并关闭" @click="dismiss">
      <X :size="17" aria-hidden="true"/>
    </button>
  </aside>
</template>

<style scoped>
.notice-bar { --tone:var(--accent); display:flex; align-items:flex-start; gap:10px; margin:0 0 16px; padding:12px 14px;
  border-radius:12px; color:var(--tone); background:color-mix(in srgb, var(--tone) 7%, var(--surface));
  border:1px solid color-mix(in srgb, var(--tone) 25%, var(--border)); }
.notice-bar.warning { --tone:var(--warning-text); }
.notice-bar > svg { flex:none; margin-top:5px; }
.notice-copy { flex:1; min-width:0; overflow-wrap:anywhere; }
button { display:flex; align-items:center; gap:8px; background:transparent; border:0; color:inherit; font:inherit;
  min-height:28px; padding:0; cursor:pointer; text-align:left; }
button:focus-visible { outline:2px solid currentColor; outline-offset:3px; }
.notice-title svg { flex:none; }
.notice-title .expanded { transform:rotate(180deg); }
small { flex:none; font-size:12px; }
.notice-detail { color:var(--text-secondary); font-size:13px; line-height:1.7; }
.notice-detail a { margin-inline-start:6px; }
.dismiss { padding:0 6px; border-radius:6px; }
.dismiss:hover { background:color-mix(in srgb, currentColor 10%, transparent); }
</style>
