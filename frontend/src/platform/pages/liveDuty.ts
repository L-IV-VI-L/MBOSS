/** 当班登记始终保存罗盘原指标，待核支付差额与已经确认的个人 GSV 分开展示。 */
import { request } from '../api'
import { formatDateTime } from '../../shared/dateTime'
import type { SelfGsvRow } from './selfGsv'

export type DutyMetric = 'PAY' | 'PAY_WITH_ANOMALIES'
export type DutySide = 'start' | 'end'
export type DutyState = 'SINGLE' | 'PENDING' | 'CONFIRMED' | 'DISPUTED'
export const metricNames: Record<DutyMetric,string> = {
  PAY: '直播间用户支付金额',
  PAY_WITH_ANOMALIES: '直播间用户支付金额（含异常交易）',
}
export const readingStates: Record<DutyState,string> = {
  SINGLE: '已登记', PENDING: '待对方核对', CONFIRMED: '双方已核对', DISPUTED: '交接有差异',
}
export type DutyVersion = {
  revision: number; at: string; metric: DutyMetric; amount: string; unit?: string
  image_url: string | null; status: DutyState; note: string; peer_name:string; author_name:string
}
export type DutyReading = DutyVersion & {id:number; can_ack:boolean; can_correct:boolean; history:DutyVersion[]}
export function readingStatus(reading:DutyReading) {
  return reading.can_ack?'待我核对':readingStates[reading.status]
}
export type DutyPeer = {key:string; employee_name:string; side:DutySide; planned_start_at:string|null; planned_end_at:string|null}
export type DutyMember = {member_id:number; project_name:string; room_name:string; role_code:SelfGsvRow['role_code']; peers:DutyPeer[]}
export const gsvStates = {PENDING_SEGMENT:'待核准实播段', PENDING_MANAGER:'待部门经理确认', CONFIRMED:'部门经理已确认', RETURNED:'已退回补证'}
export type DutyGsv = {review_id:number|null; status:keyof typeof gsvStates; amount:string; confirmed_amount:string|null; reason:string; decision_at:string|null}
export type DutyMode = 'detail'|'ack'|'review'|'manager'
export type DutyTask = DutyMember & {
  key:string; shift_id:number|null; business_date:string; employee_name:string
  planned_start_at:string|null; planned_end_at:string|null; start:DutyReading|null; end:DutyReading|null
  can_write:boolean; delta:string|null; gsv:DutyGsv|null; issue:string; reviewed:boolean
  verified_session_id:number|null; verified_participant_id:number|null; reviewed_at:string|null
  participant_options:{id:number; session_id:number; joined_at:string; left_at:string}[]
}
/** 待播预览不含人员和登记凭据，办理时仍需匹配当天获授权的完整任务。 */
export type PendingHost = {
  key:string; shift_id:number; shift_code:string; business_date:string
  project_name:string; room_name:string; planned_start_at:string; planned_end_at:string
}
export type DutyWorkspace = {
  today?:string; pending_hosts?:PendingHost[]
  can_register:boolean; can_review:boolean; tasks:DutyTask[]; ledger:DutyTask[]; reviews:DutyTask[]; temporary:DutyMember[]
  manager_queue:DutyTask[]; can_confirm_gsv:boolean; confirmed_duty_gsv:string
}
export const dutyBase='/api/pm/self-gsv/duty/'
export type DutyEntry = {
  can_register:boolean; pending_ack:boolean; manager_entry?:boolean
  pending_host_counts?:{today:number; all:number}
}
export function loadDutyEntry(shiftId?:number) {
  const query=new URLSearchParams({entry:'1'})
  if(shiftId) query.set('shift_id',String(shiftId))
  return request<DutyEntry>(dutyBase+'?'+query)
}

export function defaultDutyTask(tasks:DutyTask[], now=Date.now()) {
  if (tasks.length===1) return tasks[0].key
  const pending=tasks.filter(task=>task.start?.can_ack || task.end?.can_ack)
  const current=tasks.filter(task=>task.planned_start_at && task.planned_end_at &&
    Date.parse(task.planned_start_at)<=now && now<Date.parse(task.planned_end_at))
  const open=tasks.filter(task=>task.start && !task.end)
  const matches=[pending,current,open].find(group=>group.length)
  return matches?.length===1?matches[0].key:''
}
export function beijingDay() { return formatDateTime(new Date()).slice(0,10) }
export function loadDuty(month:string,shiftId?:number) {
  const params=new URLSearchParams({month})
  if(shiftId) params.set('shift_id',String(shiftId))
  return request<DutyWorkspace>(dutyBase+'?'+params)
}
// 局域网手机可能通过 HTTP 使用。getRandomValues 在这种环境也可用。
export function temporaryKey(member:number,day:string) {
  const bytes=crypto.getRandomValues(new Uint8Array(16))
  bytes[6]=(bytes[6] & 15) | 64
  bytes[8]=(bytes[8] & 63) | 128
  const hex=Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('')
  const uuid=[hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
  return 't:'+member+':'+day+':'+uuid
}
