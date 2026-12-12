/** 检索索引驻留在当前组件内。只使用可见字段，不跨会话缓存账号或单据。 */
import { computed, onBeforeUnmount, type Ref } from 'vue'

/** 数据版本变动时才整理字段，逐次输入只扫描已转为小写的字符串。 */
export function useTextFilter<T>(
  rows: Readonly<Ref<T[]>>, query: Ref<string>, fields: (row: T) => unknown[],
) {
  const index = computed(() => rows.value.map(row => ({
    row,
    words: fields(row).filter((word): word is string => typeof word === 'string')
      .map(word => word.toLocaleLowerCase()),
  })))
  return computed(() => {
    const term = query.value.trim().toLocaleLowerCase()
    if (!term) return rows.value
    return index.value.filter(item => item.words.some(word => word.includes(term))).map(item => item.row)
  })
}

/** 同一列表切换条件或离开页面时取消旧读取。各面板独立，不干扰并行取数和写入。 */
export function useLatestQuery() {
  let active: AbortController | undefined
  function cancel() {
    active?.abort()
    active = undefined
  }
  onBeforeUnmount(cancel)
  function begin() {
    cancel()
    active = new AbortController()
    return active.signal
  }
  return { begin, cancel }
}
