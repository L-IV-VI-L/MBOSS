import { formatDateTime } from '../shared/dateTime'

export function businessToday() { return formatDateTime(new Date()).slice(0,10) }

export function offsetDay(day:string, delta:number) {
  const date = Date.parse(day+'T00:00:00Z')
  return Number.isFinite(date) ? new Date(date+delta*86400000).toISOString().slice(0,10) : ''
}

// datetime-local 的值已按北京时间录入，不使用设备本地时区换算。
export function shiftDateError(day?:string, start?:string, end?:string) {
  if (!day) return ''
  if (day < offsetDay(businessToday(),-3)) return '只能补录最近 3 天的排班，请调整业务日期。'
  if (start && start.slice(0,10)!==day) return '计划开始时间须在业务日期当天。'
  if (end && end.slice(0,10)>offsetDay(day,1)) return '跨夜班次最晚须在业务日期的次日结束，请拆分更长的排班。'
  if (start && end && Date.parse(end+'+08:00')<=Date.parse(start+'+08:00')) return '计划结束时间须晚于开始时间。跨夜时请将结束日期选为次日。'
  return ''
}
