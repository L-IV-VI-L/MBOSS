/** 单据中展示服务端授权的业务身份；写入仍使用原字段的主键。 */
import { formatDateTime } from '../shared/dateTime'
import { display } from './businessResources'
type Row = Record<string, any>
const parts = (...values:unknown[]) => values.filter(x=>x!=null && x!=='').join(' · ')
export function timeRange(start?:string,end?:string) {
  if (!start && !end) return ''
  const a=start?formatDateTime(start):'待核', b=end?formatDateTime(end):'未结束'
  return a+' 至 '+(start && end && a.slice(0,10)===b.slice(0,10)?b.slice(11):b)
}
export function personText(row:Row,withCode=false) {
  const c=row.object_context??{}
  const role=c.role_code??row.role_code
  return parts(c.employee_name || (typeof row.participant_id==='number' || typeof row.employee_id==='number'?'历史归属待核':''),withCode||c.employee_name_ambiguous?c.employee_no:'',role?display('role_code',role):'')
}
export function locationText(row:Row,withCode=false) {
  const c=row.object_context??{}
  return parts(c.project_name,withCode||c.project_name_ambiguous?c.project_code:'',c.room_name,withCode||c.room_name_ambiguous?c.room_code:'')
}
export function intervalText(row:Row) {
  const c=row.object_context??{}
  const range=timeRange(c.interval_start_at,c.interval_end_at)
  return parts(c.business_date && !range.startsWith(c.business_date)?'业务日 '+c.business_date:'',range)
}
export function identityValue(row:Row,key:string): string|undefined {
  const c=row.object_context
  if (!c) return
  if (row[key]===null || row[key]===undefined) return
  if (row[key]==='***') return '***'
  switch(key){
    case 'participant_id':return personText(row) || '人员信息受限'
    case 'session_metric_id':return intervalText(row) || '经营区间信息受限'
    case 'project_room_id':return locationText(row) || '直播间归属待核'
    case 'room_id':return c.room_name || '直播间名称受限'
    case 'project_id':return parts(row.project_name || c.project_name,c.project_name_ambiguous?c.project_code:'') || '历史归属待核'
    case 'employee_id':return parts(c.employee_name,c.employee_name_ambiguous?c.employee_no:'') || '历史归属待核'
    case 'client_id':return c.client_name || '客户名称受限'
    case 'department_id':return c.department_name || '部门名称受限'
    case 'session_id':return parts(locationText(row),timeRange(c.session_start_at,c.session_end_at) || c.business_date) || '场次归属待核'
    case 'member_id':return personText(row) || '成员信息受限'
    case 'planned_shift_id':return c.planned_shift ? parts(c.planned_shift.shift_code,timeRange(c.planned_shift.planned_start_at,c.planned_shift.planned_end_at)) || '排班信息受限' : '排班信息受限'
    case 'settlement_feedback_id':return parts(c.settlement?.settlement_no,c.settlement?.revision_no && '第 '+c.settlement.revision_no+' 版') || '结算单信息受限'
  }
}
export function businessOption(path:string,row:Row): string|undefined {
  if (!row.object_context) return
  switch(path){
    case '/pm/project-rooms':return locationText(row,true) || '直播间归属待核'
    case '/pm/members':return parts(personText(row,true),locationText(row,true)) || '成员信息受限'
    case '/pm/live-sessions':return parts(locationText(row,true),timeRange(row.actual_start_at,row.actual_end_at)) || '场次归属待核'
    case '/pm/participants':return parts(personText(row,true),locationText(row),timeRange(row.joined_at,row.left_at)) || '参与段信息受限'
    case '/pm/live-intervals':return parts(locationText(row,true),timeRange(row.interval_start_at,row.interval_end_at)) || '经营区间信息受限'
    case '/pm/shifts':return parts(locationText(row,true),row.shift_code,timeRange(row.planned_start_at,row.planned_end_at)) || '排班信息受限'
  }
}
