<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NCheckbox, NCheckboxGroup, NModal } from 'naive-ui'
import type { ModuleCatalog } from './plans'
import { dayLabels } from './schedule'
import { compareWeekSlots, selectWeekSlots, type WeekSlot } from './weekPlan'

const props = defineProps<{ slots: WeekSlot[]; catalog: ModuleCatalog; accountName: string }>()
const emit = defineEmits<{ close: []; apply: [slots: WeekSlot[]] }>()
const checked = ref<string[]>([])
const reviewing = ref(false)
const selection = computed(() => selectWeekSlots(props.slots, checked.value))
const names = computed(() => Object.fromEntries(props.catalog.modules.map(d => [d.kind, d.name])))
// Use the same order as the day editor. Ordinals distinguish same-name manual slots.
const rows = computed(() => dayLabels.flatMap((label, i) => {
  const slots = props.slots.filter(s => s.weekday === i+1).sort(compareWeekSlots)
  return slots.map((slot, index) => ({
    slot, label: slots.length > 1 ? label + ' · 第 ' + (index+1) + ' 段' : label,
    modules: slot.modules.filter(m => m.enabled).map(m => names.value[m.kind] ?? m.kind).join('、'),
  }))
}))
const visible = computed(() => reviewing.value ? rows.value.filter(row => checked.value.includes(row.slot.id)) : rows.value)
function submit() {
  if (!selection.value.selected.length) return
  if (!reviewing.value) reviewing.value = true
  else emit('apply', selection.value.remaining)
}
</script>

<template>
  <NModal :show="true" preset="card" class="week-remove-modal" :title="reviewing ? '确认删除选中时段' : '批量删除时段'"
    style="width:min(600px,94vw);max-height:92dvh;overflow:auto" @update:show="value => { if (!value) emit('close') }">
    <div class="scope">{{ accountName }} · 只修改周计划草稿，保存后生效</div>
    <NCheckbox v-if="!reviewing" :checked="checked.length === slots.length"
      :indeterminate="!!checked.length && checked.length < slots.length"
      @update:checked="v => checked = v ? slots.map(s => s.id) : []">全选一周（{{ slots.length }} 个时段）</NCheckbox>
    <NCheckboxGroup :key="String(reviewing)" v-model:value="checked" class="rows">
      <NCheckbox v-for="{slot,label,modules} in visible" :key="slot.id" :value="slot.id" :disabled="reviewing">
        <b>{{ label }} · {{ slot.automatic ? slot.time : '手动' }} · {{ slot.name }}{{ slot.enabled ? '' : '（已停用）' }}</b>
        <small :title="modules">{{ modules || '没有启用的模块' }}</small>
      </NCheckbox>
    </NCheckboxGroup>
    <div class="impact" role="status">
      <b v-if="selection.selected.length">{{ selection.days.map(d => dayLabels[d-1]).join('、') }} · 将删除 {{ selection.selected.length }} 个时段</b>
      <span v-else>勾选要删除的时段，可跨天多选。</span>
      <div v-if="reviewing">这些时段的模块和定时将一并删除。{{ !selection.remaining.length ? '删除后整周为空。' : '' }}</div>
    </div>
    <template #footer>
      <div class="week-modal-actions">
        <NButton @click="emit('close')">取消</NButton>
        <NButton v-if="reviewing" @click="reviewing = false">返回调整</NButton>
        <NButton :type="reviewing ? 'error' : 'primary'" :disabled="!selection.selected.length" @click="submit">
          {{ reviewing ? '确认删除' : '核对选择' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.scope,small,.impact { font-size:13px; line-height:1.6; color:var(--muted); overflow-wrap:anywhere; }
.scope { margin-bottom:12px; }
.rows { display:grid; grid-template-columns:minmax(0,1fr); max-height:50dvh; overflow:auto; margin:10px 0; }
.rows .n-checkbox { padding:6px 4px; border-top:1px solid var(--border); }
.rows :deep(.n-checkbox__label) { min-width:0; }
b { color:var(--text); overflow-wrap:anywhere; }
small { display:block; font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.impact { padding:10px 12px; border-radius:8px; background:var(--surface-muted); }
.impact div { margin-top:4px; color:var(--warning-text); }
@media (max-width:500px) { .week-modal-actions { gap:6px; } }
</style>
