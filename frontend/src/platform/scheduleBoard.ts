/** 排班表只保存当前请求结果，日期、钟点统一用业务时区。 */
import { allPages, readQuery } from './api'
import { formatDateTime } from '../shared/dateTime'
import type { Page } from '../shared/types'

export const shiftsPath = '/api/pm/shifts/'
export type Role = 'HOST' | 'CONTROL'
export type Person = { employee_id:number; full_name?:string; employee_no?:string }
export type Assigned = {
  host_id?:number; second_host_id?:number; control_id?:number; full_name?:string
  host_share_percent?:string; second_host_share_percent?:string
}
export type Slot = {
  id:number; project_room_id:number; business_date:string; planned_start_at:string; planned_end_at:string
  status_code:'DRAFT'|'PUBLISHED'; base_revision_no:number; pending:boolean; staffing_status?:string
  crew:Assigned[]; choices:Partial<Record<Role, Person[]>>; removable:boolean; notice_ready:boolean
  withdrawal?:{ release_id:number; mode:'DIRECT'|'REVIEW' }; can_replace?:boolean
}
export type Template = { id:number; name:string; segments:{ start:string; end:string }[] }
type Segment = Template['segments'][number]

/** 将可见排期换算为相对所选业务日零点的分钟数，保留前一晚跨夜和次日的占用。 */
export function occupiedTimes(day:string, rows:Slot[]) {
  const midnight=Date.parse(day+'T00:00:00+08:00')
  return rows.map(row=>({
    from:Math.floor((Date.parse(row.planned_start_at)-midnight)/60000),
    to:Math.ceil((Date.parse(row.planned_end_at)-midnight)/60000),
    row,
  })).filter(t=>t.to>0 && t.from<2880)
}

export function segmentTimes(segment:Segment) {
  const minutes=(s:string)=>Number(s.slice(0,2))*60+Number(s.slice(3))
  const from=minutes(segment.start), end=minutes(segment.end)
  return {from,to:end<from ? end+1440 : end}
}

/** 默认从 9 点起找一段空档，继续添加时优先从上一段结束时接排。用户可自行修改钟点。 */
export function suggestSegment(occupied:ReturnType<typeof occupiedTimes>, segments:Segment[]):Segment {
  const added=segments.filter(s=>s.start && s.end && s.start!==s.end).map(segmentTimes)
  const busy=[...occupied,...added].sort((a,b)=>a.from-b.from)
  const clock=(n:number)=>String(Math.floor(n/60)%24).padStart(2,'0')+':'+String(n%60).padStart(2,'0')
  for(let from of [added.at(-1)?.to ?? 540,0]){
    for(const t of busy){
      if(t.from>from) break
      from=Math.max(from,t.to)
    }
    if(from>=1440) continue
    const next=busy.find(t=>t.from>from)
    return {start:clock(from),end:clock(Math.min(from+180,next?.from ?? 1440))}
  }
  return {start:'',end:''}
}
export type CrewEdit = { id:number; base_revision_no:number; hosts?:{employee_id:number;share_percent?:number}[]; control_id?:number|null }

export const weekDay = (d:string) => (new Date(d+'T00:00:00Z').getUTCDay()+6)%7
export const dayLabel = (d:string) => '周'+'一二三四五六日'[weekDay(d)]
export const md = (d:string) => d.slice(5).replace('-', '/')
export const personName = (p:Person) => [p.full_name, p.employee_no].filter(Boolean).join(' · ') || '员工 '+p.employee_id
export const hostId = (p:Assigned) => p.host_id ?? p.second_host_id
export const hosts = (s:Slot) => s.crew.filter(p=>hostId(p))
export const control = (s:Slot) => s.crew.find(p=>p.control_id)
export const names = (s:Slot,role:Role) => s.crew.filter(p=>role==='HOST'?hostId(p):p.control_id)
  .map(p=>p.full_name || '员工 '+(hostId(p) ?? p.control_id)).join('、')
export const slotTime = (s:Slot) => {
  const end = formatDateTime(s.planned_end_at)
  return formatDateTime(s.planned_start_at).slice(11,16)+'–'+(end.slice(0,10)===s.business_date?'':'次日 ')+end.slice(11,16)
}
export const editable = (s:Slot) => !s.pending && !s.staffing_status && Object.keys(s.choices).length>0
export const slotLabel = (s:Slot) => s.pending ? '待审核' : s.staffing_status ? '待核对' :
  s.status_code==='PUBLISHED' ? '已发布' : !hosts(s).length && !control(s) ? '待排人' :
  !hosts(s).length ? '待排主播' : !control(s) ? '待排场控' : '草稿'

export async function readAll<T>(url:string, signal:AbortSignal) {
  const first = await readQuery<Page<T>>(url+(url.includes('?')?'&':'?')+'page_size=100',signal)
  return allPages<T>(url,first,signal)
}
