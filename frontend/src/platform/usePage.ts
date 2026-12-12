/** 控制面列表加载器；翻页不合并不同授权状态下的旧数据。 */
import { onMounted, ref, shallowRef } from 'vue'
import type { Page } from '../shared/types'
import { errorMessage, readQuery } from './api'
import { useLatestQuery } from './search'

export function usePage<T>(path: string, fetchPage = (page: number, signal: AbortSignal) =>
  readQuery<Page<T>>(`${path}?page=${page}&page_size=20`, signal)) {
  const query = useLatestQuery()
  const rows = shallowRef<T[]>([])
  const total = ref(0)
  const page = ref(1)
  const busy = ref(false)
  const error = ref('')
  let generation = 0
  async function load(next = page.value): Promise<void> {
    const current = ++generation
    busy.value = true
    error.value = ''
    rows.value = []
    try {
      const data = await fetchPage(next, query.begin())
      if (current !== generation) return
      rows.value = data.results
      total.value = data.count
      page.value = next
    } catch (reason) {
      if (current === generation) { error.value = errorMessage(reason); total.value = 0 }
    } finally { if (current === generation) busy.value = false }
  }
  onMounted(() => load())
  return { rows, total, page, busy, error, load }
}
