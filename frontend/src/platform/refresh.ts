import { onMounted, onBeforeUnmount } from 'vue'
import { ApiError } from './api'

export function temporaryFailure(error: unknown) {
  return error instanceof ApiError && (error.status === 0 || error.status === 429 || error.status >= 500)
}

export const updatedTime = () => new Date().toLocaleTimeString('zh-CN', {hour12:false, timeZone:'Asia/Shanghai'})

/** 同一次窗口返回可能同时触发 focus 和 visibilitychange。 */
export function onVisibleRefresh(refresh: () => void) {
  let timer: number | undefined
  function schedule() {
    if (document.hidden || timer !== undefined) return
    timer = window.setTimeout(() => {
      timer = undefined
      if (!document.hidden) refresh()
    }, 0)
  }
  onMounted(() => {
    window.addEventListener('focus', schedule)
    window.addEventListener('online', schedule)
    document.addEventListener('visibilitychange', schedule)
  })
  onBeforeUnmount(() => {
    window.clearTimeout(timer)
    window.removeEventListener('focus', schedule)
    window.removeEventListener('online', schedule)
    document.removeEventListener('visibilitychange', schedule)
  })
}

/** 新响应收窄字段、明细或动作时立即采用，不能把旧授权内容留在“查看新版”之前。 */
export function narrowed(previous: unknown, next: unknown): boolean {
  if (previous == null || previous === next) return false
  if (next == null || next === '***' || (previous === true && next === false)) return true
  if (Array.isArray(previous)) {
    if (!Array.isArray(next) || next.length < previous.length) return true
    return previous.some((value, index) => {
      if (typeof value === 'string' || typeof value === 'number') return !next.includes(value)
      const match = value && typeof value === 'object' && value.id != null
        ? next.find(item => item?.id === value.id) : next[index]
      return narrowed(value, match)
    })
  }
  if (typeof previous !== 'object') return false
  if (typeof next !== 'object') return true
  return Object.entries(previous).some(([key, value]) => !Object.hasOwn(next, key)
    || narrowed(value, (next as Record<string,unknown>)[key]))
}

/** 保留仍可见的旧值供核对，同时立即移除本次响应已收回的字段、子行和动作。 */
export function visibleSnapshot<T extends object>(previous:T, next:T):T {
  if (!narrowed(previous, next)) return previous
  const allowed = Object.entries(previous).filter(([key]) => Object.hasOwn(next,key))
  return Object.fromEntries(allowed.map(([key, value]) => {
    const latest = (next as Record<string,unknown>)[key]
    return [key, narrowed(value,latest) ? latest : value]
  })) as T
}
