import { watch, type Ref } from 'vue'
import type { ModuleCatalog } from './plans'

const formatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric',
})

export function expiryLabel(expiresAt?: string | null, unavailable = false) {
  const deadline = Date.parse(expiresAt || '')
  if (!Number.isFinite(deadline)) return ''
  const date = formatter.format(deadline)
  return unavailable || Date.now() >= deadline
    ? '活动已结束 · ' + date + '截止 · 自动跳过' : '限时至 ' + date
}

// The same definitions back the chooser, existing rows and run buttons.
// Expiry changes availability without deleting saved instances.
export function watchModuleExpiry(catalog: Ref<Pick<ModuleCatalog, "modules"> | null | undefined>) {
  return watch(catalog, (value, _, onCleanup) => {
    if (!value) return
    let timer: ReturnType<typeof setTimeout>
    function update() {
      let remaining = Infinity
      for (const def of value!.modules) {
        const delay = Date.parse(def.expires_at || '') - Date.now()
        if (!Number.isFinite(delay)) continue
        if (delay > 0) remaining = Math.min(remaining, delay)
        else {
          def.available = false
          def.notice = '活动已结束，自动跳过'
        }
      }
      // Timeouts are signed 32-bit milliseconds.
      if (Number.isFinite(remaining)) timer = setTimeout(update, Math.min(remaining, 86400000))
    }
    update()
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true, flush: 'sync' })
}
