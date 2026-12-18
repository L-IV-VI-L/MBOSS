/** 仅将正式页面纳入导航。菜单和控制面能力均来自当前会话。 */
import { computed } from 'vue'
import { businessResources } from './businessResources'
import { session } from './session'

export const systems = [
  { key: 'hr', name: '人力资源', icon: 'accounts', path: '/hr' },
  { key: 'pm', name: '项目管理', icon: 'departments', path: '/pm' },
  { key: 'finance', name: '财务管理', icon: 'modules', path: '/finance' },
  { key: 'platform', name: '平台设置', icon: 'roles', path: '/platform' },
]
export const resourceMenus = [
  { code: 'assistant.conversation.menu.use', path: '/assistant', name: '使用助手', icon: 'modules' },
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
/** 分析入口沿用所需的报表菜单，原单和数据范围在后端逐项复核。 */
export const financeAnalysisPages = [
  {kind:'income-invoice', path:'/finance/income-invoice-analysis', name:'收入与开票看板', menu:'finance.reconciliation.menu.list'},
  {kind:'collections', path:'/finance/collections-analysis', name:'回款分析看板', menu:'finance.reconciliation.menu.list'},
  {kind:'costs', path:'/finance/cost-analysis', name:'成本分析看板', menu:'finance.project_labor.menu.list'},
] as const
// 导航、首页和查找功能共享本次会话的可见菜单集合，权限更新后由 Vue 同步失效。
const menuCodes = computed(() => new Set(session.menus.map(menu => menu.code)))
export function systemLinks(key: string) {
  const menus = menuCodes.value
  if (key === 'platform') return [
    ...(session.platformControl ? controlMenus : []),
    ...resourceMenus.filter(item => menus.has(item.code)),
  ]
  const links = businessResources.filter(item => item.system === key && menus.has(item.menu)
    // 有排班入口的岗位在排班内查发布记录。仅获发布权限的岗位仍需要独立入口。
    && !(item.menu === 'pm.schedule_release.menu.manage' && menus.has('pm.shift.menu.manage'))
    && !(item.menu === 'pm.participant.menu.manage' && (menus.has('pm.self_gsv.menu.manage') || menus.has('pm.live_session.menu.manage')))
    && !(item.menu === 'pm.live_session.menu.manage' && menus.has('pm.self_gsv.menu.manage'))
    && !(item.menu === 'pm.host_external_rank.menu.manage' && menus.has('pm.host_report.menu.manage'))).map(item => ({
    path: item.path, name: item.name, icon: systems.find(s => s.key === key)!.icon,
  }))
  if (key === 'finance') {
    links.push(...financeAnalysisPages.filter(item => menus.has(item.menu)).map(({path,name}) => ({path,name,icon:'modules'})))
  }
  return links
}
export function visibleSystems() {
  return systems.filter(system => systemLinks(system.key).length > 0)
}
/** 月度办理沿用现有业务菜单；只查本人工资和只做排班的账号仍用其原入口。 */
export function monthlyWorkspace(key:string) {
  if (key === 'pm' && session.menus.some(menu =>
    ['pm.close_review.menu.manage', 'pm.month_result.menu.manage'].includes(menu.code))) {
    return {path:'/pm', name:'项目月结工作台', icon:'departments'}
  }
  if (key === 'hr' && session.menus.some(menu =>
    ['hr.attendance_month.menu.manage', 'hr.payroll_run.menu.manage', 'hr.employee_cost.menu.manage'].includes(menu.code))) {
    return {path:'/hr', name:'部门月度核薪', icon:'accounts'}
  }
}

/** 组内次序按业务办理顺序排列，未授权功能和空组由本次会话过滤。 */
const workflows: Record<string, {name:string; paths:string[]}[]> = {
  platform: [
    {name:'账号与权限', paths:['accounts','roles','delegated-roles']},
    {name:'组织与配置', paths:['departments','modules','dictionaries']},
    {name:'文件与审计', paths:['files','audit']},
  ],
  pm: [
    {name:'项目与团队', paths:['projects','project-rooms','members']},
    {name:'客户与直播间', paths:['clients','rooms']},
    {name:'排班与实播', paths:['shifts','schedule-releases','self-gsv','live-sessions','participants']},
    {name:'经营数据与业绩', paths:['project-exceptions','monthly-targets','readings','live-intervals','attributions','violations','monthly-metrics','host-report','host-external-ranks']},
    {name:'成本与月结', paths:['labor-shares','close-reviews','month-results']},
    {name:'项目财务分析', paths:['revenue-board']},
  ],
  hr: [
    {name:'组织与人员', paths:['departments','positions','employees']},
    {name:'出勤与绩效', paths:['attendance-months','performance-schemes','achievements','performance-adjustments']},
    {name:'工资与成本', paths:['wage-settings','wage-entries','payroll-runs','payroll','employee-costs']},
  ],
  finance: [
    {name:'结算与开票', paths:['income','invoice-applications','invoices']},
    {name:'应收与回款', paths:['bank-entries','receivables','collection-follow','receipts']},
    {name:'费用与报销', paths:['payment-queue','reimbursements','manual-expenses']},
    {name:'资金核对', paths:['cash-days']},
    {name:'收入与对账', paths:['project-income','reconciliation','income-invoice-analysis','collections-analysis']},
    {name:'经营报表', paths:['company-reports','cost-analysis','operating-expenses','project-labor']},
    {name:'财报管理', paths:['financial-statements']},
    {name:'设置', paths:['settings','expense-mappings']},
  ],
}
export function systemGroups(key:string) {
  const links = systemLinks(key)
  if (!workflows[key]) return [{name:'管理功能', links}]
  const remaining = new Map(links.map(link => [link.path, link]))
  const groups = workflows[key].map(group => ({
    name:group.name,
    links:group.paths.flatMap(slug => {
      const path = key === 'platform' ? '/' + slug : '/' + key + '/' + slug
      const link = remaining.get(path)
      remaining.delete(path)
      return link ? [link] : []
    }),
  }))
  // 新接入的获准路由仍然可达，发布时再按业务归入对应组。
  if (remaining.size) groups.push({name:'其他功能', links:[...remaining.values()]})
  return groups.filter(group => group.links.length)
}

/** 各系统优先放日常办理入口；专岗只看到本次会话获准的项目。 */
export function workbenchTasks() {
  const priority: Record<string, string[]> = {
    hr: ['/hr/attendance-months', '/hr/employees', '/hr/payroll-runs', '/hr/achievements', '/hr/payroll'],
    pm: ['/pm/shifts', '/pm/projects', '/pm/close-reviews', '/pm/live-sessions'],
    finance: ['/finance/receipts', '/finance/reconciliation', '/finance/reimbursements', '/finance/invoices'],
    platform: ['/accounts', '/roles', '/delegated-roles'],
  }
  return visibleSystems().flatMap(area => {
    const links = systemLinks(area.key)
    const preferred = priority[area.key].flatMap(path => links.filter(link => link.path === path))
    return [...new Map([...preferred, ...links].map(link => [link.path, link])).values()]
      .filter(link => link.path !== '/pm/self-gsv').slice(0, 2)
      .map(link => ({ ...link, area: area.name, system: area.key, icon: area.icon }))
  })
}
