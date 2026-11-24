/** 路由只做交互守卫；每个实际 API 仍由后端重新授权。 */
import { createRouter, createWebHistory } from 'vue-router'
import { businessResources } from './businessResources'
import { canAccessProjectPerformance, projectPerformancePath, systems, systemLinks } from './resourceMenus'
import { refreshSession, session } from './session'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: () => import('./pages/LoginPage.vue'), meta: { public: true } },
    { path: '/unavailable', component: () => import('./pages/UnavailablePage.vue'), meta: { public: true } },
    { path: '/', component: () => import('./AppShell.vue'), children: [
      { path: '', component: () => import('./pages/HomePage.vue'), meta: { title: '工作台' } },
      ...systems.map(area => ({ path: area.path.slice(1), component: () => import('./pages/SystemPage.vue'),
        props: { systemKey: area.key }, meta: { title: area.name, system: area.key } })),
      ...businessResources.map(item => ({ path: item.path.slice(1), component: item.menu === 'hr.monthly_roi.menu.manage' ? () => import('./pages/MonthlyRoiPage.vue') : () => import('./pages/LedgerPage.vue'),
        props: { resource: item }, meta: { title: item.name, menu: item.menu } })),
      { path: projectPerformancePath.slice(1), component: () => import('./pages/LedgerPage.vue'),
        props: { resource:businessResources.find(item => item.path==='/pm/projects'), choosePerformance:true },
        meta: {title:'项目绩效方案', menu:'pm.project.menu.manage'} },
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
  if (to.path===projectPerformancePath && !canAccessProjectPerformance()) return '/'
  if (to.meta.menu && !session.menus.some(menu => menu.code === to.meta.menu)) return '/'
  return true
})
