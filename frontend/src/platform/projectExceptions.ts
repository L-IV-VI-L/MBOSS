/** 项目异常列表、来源选择和办理详情共用同一套业务字段与状态。 */
import { formatDateTime } from '../shared/dateTime'

export const exceptionApi = '/api/pm/project-exceptions/'
export const exceptionPath = '/pm/project-exceptions'
export const exceptionMenu = 'pm.project_exception.menu.manage'
export const exceptionStates = {OPEN:'待分派', ASSIGNED:'待执行', IN_REVIEW:'待复盘', CLOSED:'已关闭'} as const
export const stateColors = {OPEN:'gold', ASSIGNED:'blue', IN_REVIEW:'processing', CLOSED:'green'} as const
export const sourceTypes = {SHIFT:'班次经营日报', HEALTH:'项目健康灯', RECEIPT:'客户月报异议'} as const
export type SourceType = keyof typeof sourceTypes
export type State = keyof typeof exceptionStates
export type Action = 'assign' | 'feedback' | 'review'
export type Source = {type:SourceType; id:number; label:string; date:string}
export type Project = {id:number; name:string; can_create:boolean}
export type Options = {projects:Project[]; sources:Source[]; assignees:{id:number;label:string}[]}
export type Item = {
  id:number; project_id:number; project_name:string|null; month:string; title:string; description:string
  source_type:SourceType; source_id:number; source_label:string|null; status:State; revision:number
  assignee_id:number|null; assignee_label:string|null; due_on:string|null; actions:Action[]
}
export type Event = {action?:string;note?:string;actor?:string;created_at?:string;evidence?:string;verification_shift_id?:number;verification_shift_label?:string;assignee_label?:string;due_on?:string}
export type Detail = Item & {events:Event[]}
export type List = {count:number;results:Item[];filter_fields?:string[];capabilities:{can_create:boolean}}
export type Saved = Pick<Item,'id'|'status'|'revision'>
export function exceptionMonth(timestamp?:string) {
  return formatDateTime(timestamp || new Date()).slice(0,7)
}
/** 从原单进入时带入来源编号，提交前会再次核对其项目、月份和可见性。 */
export function sourceRoute(project:number, month:string, type:SourceType, source:number) {
  return {path:exceptionPath,query:{project_id:String(project),month,source_type:type,source_id:String(source)}}
}
