/** 已实现资源菜单的固定路由映射；不信任后端菜单 path 作为任意跳转目标。 */
export const resourceMenus = [
  { code: 'infra.file.menu.manage', path: '/files', name: '私有文件', icon: 'modules' },
  { code: 'rbac.role.menu.delegated', path: '/delegated-roles', name: '受限角色管理', icon: 'roles' },
  { code: 'infra.dictionary.menu.manage', path: '/dictionaries', name: '数据字典', icon: 'modules' },
  { code: 'infra.audit.menu.list', path: '/audit', name: '安全审计', icon: 'roles' },
]
