/** 项目页与 HR 方案页共用服务端已裁剪的项目备选和个人绑定。 */
import { request } from './api'

export type ProjectBindings = {
  options: {scheme_id:number;plan_name:string}[]
  choices: {scheme_id:number;employee_id:number}[]
  members: {employee_id:number;name?:string;employee_no?:string}[]
  all_members_snapshot: string|null
  write_fields: string[]
}
/** 项目备选和项目人员名册都标注同一方案编号，便于跨入口核对同名方案。 */
export function boundSchemeLabel(option:{scheme_id:number;plan_name:string}) {
  return option.plan_name+' · #'+option.scheme_id
}

export function readProjectBindings(projectId:number) {
  return request<ProjectBindings>('/api/hr/scheme-bindings/'+projectId+'/')
}
