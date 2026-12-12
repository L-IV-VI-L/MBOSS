/** 带服务端交互提示的资源分页；激活时重读，离开后忽略旧响应。 */
import { onMounted, onUnmounted, ref, shallowRef } from 'vue'
import type { Page } from '../shared/types'
import { useLatestQuery } from './search'
import { errorMessage, readQuery } from './api'

export function useResourcePage<T>(path: () => string) {
  const rows = shallowRef<T[]>([]), total = ref(0), page = ref(1), busy = ref(false), error = ref('')
  const createFields = ref<string[]>([]), queryFields = ref<string[]>([])
  const canUpload = ref(false)
  const lookup = useLatestQuery()
  let generation = 0, disposed = false
  async function load(next = page.value) {
    const current = ++generation
    rows.value = []; total.value = 0; createFields.value = []; queryFields.value = []; canUpload.value = false; error.value = ''; busy.value = true
    try {
      const url = path()
      const data = await readQuery<Page<T> & { create_fields?: string[]; query_fields?: string[]; can_upload?: boolean }>(`${url}${url.includes('?') ? '&' : '?'}page=${next}&page_size=20`, lookup.begin())
      if (disposed || current !== generation) return
      rows.value = data.results; total.value = data.count; page.value = next
      createFields.value = data.create_fields ?? []; queryFields.value = data.query_fields ?? []
      canUpload.value = data.can_upload === true
    } catch (reason) { if (!disposed && current === generation) error.value = errorMessage(reason) }
    finally { if (!disposed && current === generation) busy.value = false }
  }
  function refresh() { if (!busy.value && document.visibilityState === 'visible') void load() }
  onMounted(() => { void load(); window.addEventListener('focus', refresh); document.addEventListener('visibilitychange', refresh) })
  onUnmounted(() => { disposed = true; generation++; window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh) })
  return { rows, total, page, busy, error, load, createFields, queryFields, canUpload }
}
