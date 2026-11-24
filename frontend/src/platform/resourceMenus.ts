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
// 项目绩效入口复用项目列表与既有计薪、ROI 菜单，详情仍按本项目返回的字段决定能否办理。
export const projectPerformancePath = '/pm/project-performance'
export function canAccessProjectPerformance() {
  const menus = new Set(session.menus.map(menu => menu.code))
  return menus.has('pm.project.menu.manage') && (menus.has('hr.project_plan.menu.manage') || menus.has('hr.roi_plan.menu.manage'))
}
export function systemLinks(key: string) {
  const menus = new Set(session.menus.map(m => m.code))
  if (key === 'platform') return [
    ...(session.platformControl ? controlMenus : []),
    ...resourceMenus.filter(item => menus.has(item.code)),
  ]
  const links = businessResources.filter(item => item.system === key && menus.has(item.menu)).map(item => ({
    path: item.path, name: item.name, icon: systems.find(s => s.key === key)!.icon,
  }))
  if (key==='pm' && canAccessProjectPerformance()) links.push({path:projectPerformancePath,name:'项目绩效方案',icon:'departments'})
  return links
}
export function visibleSystems() {
  return systems.filter(system => systemLinks(system.key).length > 0)
}

/** 组内次序按业务办理顺序排列，未授权功能和空组由本次会话过滤。 */
const workflows: Record<string, {name:string; paths:string[]}[]> = {
  pm: [
    {name:'项目与团队', paths:['projects','project-performance','project-rooms','members']},
    {name:'客户与直播间', paths:['clients','rooms']},
    {name:'排班与实播', paths:['shifts','live-sessions','participants']},
    {name:'经营数据与业绩', paths:['readings','live-intervals','attributions','monthly-metrics']},
    {name:'成本与月结', paths:['labor-shares','close-reviews','month-results']},
  ],
  hr: [
    {name:'组织与人员', paths:['departments','positions','employees']},
    {name:'出勤与绩效', paths:['attendance-months','project-plans','roi-plans','monthly-roi']},
    {name:'工资与成本', paths:['payroll-runs','payroll','employee-costs']},
  ],
  finance: [
    {name:'结算与开票', paths:['income','invoices']},
    {name:'应收与回款', paths:['receivables','receipts']},
    {name:'费用与报销', paths:['reimbursements']},
    {name:'收入与对账', paths:['project-income','reconciliation']},
  ],
}
export function systemGroups(key:string) {
  const links = systemLinks(key)
  if (!workflows[key]) return [{name:'管理功能', links}]
  const remaining = new Map(links.map(link => [link.path, link]))
  const groups = workflows[key].map(group => ({
    name:group.name,
    links:group.paths.flatMap(slug => {
      const path = '/' + key + '/' + slug
      const link = remaining.get(path)
      remaining.delete(path)
      return link ? [link] : []
    }),
  }))
  // 新接入的获准路由仍然可达，发布时再按业务归入对应组。
  if (remaining.size) groups.push({name:'其他功能', links:[...remaining.values()]})
  return groups.filter(group => group.links.length)
}
