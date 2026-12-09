/** 角色编辑和账号分配使用相同的中文路径；提交时仍使用发布目录的稳定标识。 */
import type { Permission } from '../shared/types'

export const scopes = [
  { value:'ALL', label:'全部记录' }, { value:'SELF', label:'本人' },
  { value:'DEPT', label:'本部门' }, { value:'DEPT_AND_CHILD', label:'本部门及下级' },
  { value:'CUSTOM', label:'指定部门' },
]
export const readStates = [
  { value:'HIDDEN', label:'隐藏' }, { value:'MASKED', label:'脱敏' }, { value:'PLAIN', label:'明文' },
]

export function systemName(module: string, publishedName?: string) {
  if (['core','org','rbac','infra'].includes(module)) return '平台设置'
  const names: Record<string,string> = { hr:'人力资源', pm:'项目管理', finance:'财务管理', assistant:'使用助手' }
  return publishedName || names[module] || '其他系统'
}

export function menuLabel(permission: Permission) {
  const system = systemName(permission.module, permission.module_name)
  // 菜单名与功能名相同的入口只显示一次；有专属子入口时保留完整层级。
  return [...new Set([system, permission.resource_name, permission.name])].join(' / ')
}

export function indexPermissions(rows: Permission[]) {
  const byCode = new Map(rows.map(p => [p.code,p]))
  const features = new Map<string,Map<string,string>>()
  const actions = new Map<string,Permission[]>()
  const fields = new Map<string,Permission[]>()
  for (const p of rows) {
    if (p.kind === 'MENU') continue
    const index = p.kind === 'ACTION' ? actions : fields
    if (!index.has(p.resource)) index.set(p.resource,[])
    index.get(p.resource)!.push(p)
    if (p.kind === 'ACTION') {
      const system = systemName(p.module,p.module_name)
      if (!features.has(system)) features.set(system,new Map())
      features.get(system)!.set(p.resource,p.resource_name)
    }
  }
  return { byCode, features, actions, fields, menus:rows.filter(p => p.kind === 'MENU') }
}
