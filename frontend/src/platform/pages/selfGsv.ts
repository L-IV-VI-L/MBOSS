import { formatDateTime } from '../../shared/dateTime'

export type ReadingTarget = 'before' | 'after'
export type RecognitionContext = {
  participant:number
  revision:number
  slot:'screenshot'|'screenshot_after'
  before:string
  after:string
}

export type SelfGsvEntry = {
  id:number
  revision:number
  status:'DRAFT'|'SUBMITTED'|'CONFIRMED'
  before:string|null
  after:string|null
  delta:string|null
  screenshot_url:string|null
  screenshot_after_url?:string|null
}
export type SelfGsvRow = {
  participant_id:number
  project_name:string
  room_name:string
  employee_name:string
  business_date:string
  joined_at:string
  left_at:string
  role_code:'HOST'|'CONTROL'
  can_write:boolean
  can_review:boolean
  review_token?:string|null
  intervals:{id:number;start_at:string;end_at:string}[]
  review_issue:string
  confirmation_stale:boolean
  entry:SelfGsvEntry|null
  history:SelfGsvEntry[]
}

export const roleNames = { HOST:'主播', CONTROL:'场控' }
export const statusNames = { DRAFT:'待补', SUBMITTED:'待复核', CONFIRMED:'已复核' }

// 与服务端的 6 位小数精度一致。乘为整数后计算，避免两个大额读数相减损失精度。
export function microYuan(value:string):bigint|null {
  if (!/^\d{1,16}(?:\.\d{1,6})?$/.test(value)) return null
  const [whole, fraction=''] = value.split('.')
  return BigInt(whole) * 1000000n + BigInt(fraction.padEnd(6,'0'))
}
export function decimalYuan(value:bigint) {
  const fraction = (value % 1000000n).toString().padStart(6,'0').replace(/0+$/,'')
  return (value / 1000000n).toString() + (fraction ? '.'+fraction : '')
}
export function displayYuan(value:string|null|undefined) {
  if (value == null || value === '') return '—'
  const [whole, fraction=''] = value.split('.')
  const digits = fraction.replace(/0+$/,'').padEnd(2,'0')
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g,',') + '.' + digits
}
export function intervalLabel(start:string,end:string) {
  const a = formatDateTime(start), b = formatDateTime(end)
  return a.slice(11,16) + ' – ' + (a.slice(0,10) === b.slice(0,10) ? b.slice(11,16) : b.slice(0,16))
}
