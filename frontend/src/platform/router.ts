/** 路由只做交互守卫；每个实际 API 仍由后端重新授权。 */
import type { Component } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { businessResources } from './businessResources'
import { financeAnalysisPages, systems, systemLinks } from './resourceMenus'
import { refreshSession, session } from './session'

const businessPages: Record<string, () => Promise<{ default: Component }>> = {
  'pm.shift.menu.manage': () => import('./pages/SchedulePage.vue'),
  'finance.invoice_application.menu.list': () => import('./pages/InvoiceApplications.vue'),
  'finance.collection_follow.menu.list': () => import('./pages/CollectionFollow.vue'),
  'finance.payment_queue.menu.list': () => import('./pages/PaymentQueue.vue'),
  'finance.cash_day.menu.list': () => import('./pages/CashDays.vue'),
  'finance.bank_entry.menu.list': () => import('./pages/BankEntries.vue'),
  'finance.settings.menu.list': () => import('./pages/FinanceSettings.vue'),
  'finance.expense_mapping.menu.list': () => import('./pages/ExpenseMappings.vue'),
  'finance.company_report.menu.list': () => import('./pages/CompanyReport.vue'),
  'finance.financial_statement.menu.list': () => import('./pages/FinancialStatements.vue'),
  'finance.operating_expenses.menu.list': () => import('./pages/MonthlyExpenses.vue'),
  'pm.self_gsv.menu.manage': () => import('./pages/SelfGsvPage.vue'),
  'pm.project_exception.menu.manage': () => import('./pages/ProjectExceptions.vue'),
  'finance.project_labor.menu.list': () => import('./pages/ProjectLaborReport.vue'),
  'hr.commission_scheme.menu.manage': () => import('./pages/SchemeLibrary.vue'),
  'pm.host_report.menu.manage': () => import('./pages/HostReport.vue'),
  'pm.host_external_rank.menu.manage': () => import('./pages/HostExternalRankings.vue'),
  'pm.revenue_board.menu.manage': () => import('./pages/RevenueBoard.vue'),
  'hr.achievement.menu.manage': () => import('./pages/AchievementPage.vue'),
  'hr.wage_standard.menu.manage': () => import('./pages/WageSettingsPage.vue'),
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: () => import('./pages/LoginPage.vue'), meta: { public: true } },
    { path: '/unavailable', component: () => import('./pages/UnavailablePage.vue'), meta: { public: true } },
    { path: '/', component: () => import('./AppShell.vue'), children: [
      { path: '', component: () => import('./pages/HomePage.vue'), meta: { title: '工作台' } },
      ...systems.map(area => ({ path: area.path.slice(1), component: () => import('./pages/SystemPage.vue'),
        props: { systemKey: area.key }, meta: { title: area.name, system: area.key } })),
      ...businessResources.map(item => ({ path: item.path.slice(1), component: businessPages[item.menu] ?? (() => import('./pages/LedgerPage.vue')),
        props: { resource: item }, meta: { title: item.name, menu: item.menu } })),
      ...financeAnalysisPages.map(item => ({ path: item.path.slice(1),
        component: item.kind === 'costs' ? () => import('./pages/CostAnalysis.vue') : () => import('./pages/FinanceAnalysis.vue'),
        props: item.kind === 'costs' ? {} : {kind:item.kind}, meta: {title:item.name, menu:item.menu} })),
      { path:'pm/project-performance', redirect:'/pm/projects' },
      { path:'hr/project-plans', redirect:'/hr/performance-schemes' },
      { path: 'assistant', component: () => import('./pages/AssistantPage.vue'), meta: { title: '使用助手', menu: 'assistant.conversation.menu.use' } },
      { path: 'password', component: () => import('./pages/PasswordPage.vue'), meta: { title: '修改密码' } },
      { path: 'accounts', component: () => import('./pages/AccountsPage.vue'), meta: { title: '账号管理', control: true } },
      { path: 'roles', component: () => import('./pages/RolesPage.vue'), meta: { title: '角色与权限', control: true } },
      { path: 'delegated-roles', component: () => import('./pages/DelegatedRolesPage.vue'), meta: { title: '受限角色管理', menu: 'rbac.role.menu.delegated' } },
      { path: 'dictionaries', component: () => import('./pages/DictionariesPage.vue'), meta: { title: '数据字典', menu: 'infra.dictionary.menu.manage' } },
      { path: 'dictionaries/:dictionaryId', component: () => import('./pages/DictionariesPage.vue'), meta: { title: '字典选项', menu: 'infra.dictionary.menu.manage' } },
      { path: 'audit', component: () => import('./pages/AuditPage.vue'), meta: { title: '安全审计', menu: 'infra.audit.menu.list' } },
      { path: 'files', component: () => import('./pages/FilesPage.vue'), meta: { title: '私有文件', menu: 'infra.file.menu.manage' } },
      { path: 'departments', component: () => import('./pages/DepartmentsPage.vue'), meta: { title: '部门管理', control: true } },
      { path: 'modules', component: () => import('./pages/ModulesPage.vue'), meta: { title: '模块管理', control: true } },
    ] },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  if (to.path === '/unavailable') return true
  try { await refreshSession() } catch { return '/unavailable' }
  if (!session.user) return to.meta.public ? true : '/login'
  if (session.user.must_change_password && to.path !== '/password') return '/password'
  if (to.path === '/login') return '/'
  if (typeof to.meta.system === 'string' && !systemLinks(to.meta.system).length) return '/'
  if (to.meta.control && !session.platformControl) return '/'
  if (to.meta.menu && !session.menus.some(menu => menu.code === to.meta.menu)) return '/'
  if (to.path === '/pm/schedule-releases' && session.menus.some(m=>m.code==='pm.shift.menu.manage')) {
    return {path:'/pm/shifts',query:to.query,hash:'#history',replace:true}
  }
  return true
})
