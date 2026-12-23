import { computed, onScopeDispose, ref, watch } from 'vue'
import { request, type ModelEntry, type ModelList, type Preset } from './wsClient'

type Endpoint = {
  id: string
  kind: Preset['kind']
  base_url: string
  api_key: string
  allow_tailnet_http: boolean
}

// One request at a time over the owner connection or authenticated launcher.
// Invalidate results immediately on edits, even during the debounce interval.
export function useModelCatalog(endpoint: () => Endpoint | null, send = request) {
  const models = ref<ModelEntry[]>([])
  const truncated = ref(false)
  const loading = ref(false)
  const error = ref('')
  const capable = computed(() => models.value.filter(row => row.image && row.tools).length)
  let revision = 0, timer: ReturnType<typeof setTimeout> | undefined
  let inFlight = false, queued = false

  function reset() {
    ++revision
    clearTimeout(timer)
    models.value = []
    error.value = ''
    truncated.value = loading.value = queued = false
  }
  async function refresh() {
    clearTimeout(timer)
    if (!endpoint()) return
    loading.value = true
    error.value = ''
    if (inFlight) { queued = true; return }
    inFlight = true
    const turn = revision
    try {
      const response = await send<ModelList>('agent_profile_models', { profile: endpoint() })
      if (turn !== revision) return
      models.value = response.models
      truncated.value = response.truncated
    } catch (e) {
      if (turn === revision) error.value = e instanceof Error ? e.message : '未能读取列表，可手动填写模型 ID'
    } finally {
      inFlight = false
      if (turn === revision) loading.value = false
      if (queued) { queued = false; void refresh() }
    }
  }
  watch(endpoint, target => {
    reset()
    if (target) {
      loading.value = true
      timer = setTimeout(refresh, 600)
    }
  }, { flush: 'sync' })
  onScopeDispose(reset)
  return { models, truncated, capable, loading, error, refresh }
}
