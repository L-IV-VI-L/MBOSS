/** 仅将正式页面纳入导航。菜单和控制面能力均来自当前会话。 */
import { businessResources } from './businessResources'
import { session } from './session'

export const systems = [
  { key: 'hr', name: '人力资源', icon: 'accounts', path: '/hr' },
  { key: 'pm', name: '项目管理', icon: 'departments', path: '/pm' },
  { key: 'finance', name: '财务管理', icon: 'modules', path: '/finance' },
  { key: 'platform', name: '平台设置', icon: 'roles', path: '/platform' },
]
export const resourceMenus = [
  { code: 'infra.file.menu.manage', path: '/files', name: '私有文件', icon: 'modules' },
  { code: 'rbac.role.menu.delegated', path: '/delegated-roles', name: '受限角色管理', icon: 'roles' },
  { code: 'infra.dictionary.menu.manage', path: '/dictionaries', name: '数据字典', icon: 'modules' },
  { code: 'infra.audit.menu.list', path: '/audit', name: '安全审计', icon: 'roles' },
]
const controlMenus = [
  { path: '/accounts', name: '账号管理', icon: 'accounts' },
  { path: '/roles', name: '角色与权限', icon: 'roles' },
  { path: '/departments', name: '部门管理', icon: 'departments' },
  { path: '/modules', name: '模块管理', icon: 'modules' },
]
export function systemLinks(key: string) {
  const menus = new Set(session.menus.map(m => m.code))
  if (key === 'platform') return [
    ...(session.platformControl ? controlMenus : []),
    ...resourceMenus.filter(item => menus.has(item.code)),
  ]
  return businessResources.filter(item => item.system === key && menus.has(item.menu)).map(item => ({
    path: item.path, name: item.name, icon: systems.find(s => s.key === key)!.icon,
  }))
}
export function visibleSystems() {
  return systems.filter(system => systemLinks(system.key).length > 0)
}
