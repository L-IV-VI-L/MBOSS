/** 项目页与 HR 方案页共用服务端已裁剪的项目备选和个人绑定。 */
import { request } from './api'

export type ProjectBindings = {
  options: {scheme_id:number;plan_name:string}[]
  choices: {scheme_id:number;employee_id:number}[]
  write_fields: string[]
}
export function readProjectBindings(projectId:number) {
  return request<ProjectBindings>('/api/hr/scheme-bindings/'+projectId+'/')
}
