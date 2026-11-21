/** 业务时间统一以北京时间展示，与查看人的设备时区无关。 */
const beijingTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', calendar: 'gregory', numberingSystem: 'latn', hourCycle: 'h23',
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
})

// 只接受带时区的接口时间。业务日期、月份及表单中的本地时间有各自的语义。
const zonedTimestamp = /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)$/i

export function formatDateTime(value: unknown): string {
  if (!(value instanceof Date) && (typeof value !== 'string' || !zonedTimestamp.test(value))) return '—'
  const date = value instanceof Date ? value : new Date(value)
  if (!Number.isFinite(date.getTime())) return '—'
  const parts = Object.fromEntries(beijingTime.formatToParts(date).map(part => [part.type, part.value]))
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`
}

// 财务预览的旧接口约定，无偏移的时间已经是北京时间；新版同时支持显式偏移。
export function formatBeijingDateTime(value: unknown): string {
  if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?$/.test(value)) {
    return formatDateTime(value + '+08:00')
  }
  return formatDateTime(value)
}
