/** 用真实浏览器与真实隔离后端联验，无 mock API；凭证仅来自测试进程环境。 */
import { expect, test, type Page } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { formatBeijingDateTime, formatDateTime } from '../src/shared/dateTime'

const adminPassword = process.env.MBOSS_E2E_ADMIN_PASSWORD!
const memberPassword = process.env.MBOSS_E2E_MEMBER_PASSWORD!
const newPassword = process.env.MBOSS_E2E_NEW_PASSWORD!
const delegatePassword = process.env.MBOSS_E2E_DELEGATE_PASSWORD!

async function login(page: Page, username = 'browser_admin', password = adminPassword) {
  await page.goto('/login')
  await page.getByRole('textbox', { name: '登录名', exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  const response = page.waitForResponse(r => r.url().endsWith('/api/core/auth/login/') && r.request().method() === 'POST', { timeout: 10000 })
  await page.getByRole('button', { name: '登录', exact: true }).click()
  expect((await response).status()).toBe(200)
}

/** 桌面侧栏、折叠浮层和移动抽屉都使用同一个有名称的导航地标。 */
function mainNav(page: Page) {
  return page.getByRole('navigation', { name: '主导航', exact: true })
}

/** 已展开的系统保留原状，便于从同组的上一页继续访问下一项。 */
async function expandSystem(page: Page, name: string) {
  const group = mainNav(page).getByRole('button', { name, exact: true })
  if (await group.getAttribute('aria-expanded') === 'false') await group.click()
  await expect(group).toHaveAttribute('aria-expanded', 'true')
}

async function openEntry(page: Page, system: string, name: string) {
  await expandSystem(page, system)
  await mainNav(page).getByRole('link', { name, exact: true }).click()
}

/** 从实际分页中选择角色，其他业务新增测试岗位时角色可能落在下一页。 */
async function configureRole(page: Page, name: string) {
  await expect(page.getByRole('dialog')).toBeHidden()
  const row = page.getByRole('row').filter({hasText:name})
  const table = page.locator('.table-panel')
  for (let current = 1; ; current++) {
    await expect(table.locator('tbody tr[data-row-key]').first()).toBeVisible()
    if (await row.count()) break
    const next = table.locator('.ant-pagination-next')
    if (!await next.count() || await next.getAttribute('aria-disabled') === 'true') break
    await next.click()
    await expect(table.locator('.ant-pagination-item-active')).toHaveText(String(current+1))
  }
  await row.getByRole('button',{name:'配置角色'}).click()
}

async function logout(page: Page) {
  await page.getByRole('button', { name: '账号菜单', exact: true }).click()
  await expect(page.getByRole('link', { name: '修改密码', exact: true })).toHaveAttribute('href', '/password')
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
}

test.describe.configure({ mode: 'serial' })

test('带时区的时刻与旧财务接口的北京时间统一显示到秒', () => {
  expect(formatDateTime('2026-11-18T01:00:00+00:00')).toBe('2026-11-18 09:00:00')
  expect(formatDateTime('2026-12-31T16:00:00.123456Z')).toBe('2027-01-01 00:00:00')
  expect(formatDateTime('2026-11-18T09:00+08:00')).toBe('2026-11-18 09:00:00')
  expect(formatBeijingDateTime('2026-11-18T09:00:00')).toBe('2026-11-18 09:00:00')
  expect(formatBeijingDateTime('2026-11-18T01:00:00Z')).toBe('2026-11-18 09:00:00')
  for (const value of [null, undefined, '', '2026-11', '2026-11-18', '2026-11-18T09:00:00', '时间待确认']) {
    expect(formatDateTime(value)).toBe('—')
  }
})

test('登录、真实健康检查、刷新恢复和退出', async ({ page }) => {
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: '登录工作台' })).toBeVisible()
  await mkdir('../.cache/frontend-preview', { recursive: true })
  await page.screenshot({ path: '../.cache/frontend-preview/login.png', fullPage: true })
  await login(page)
  if (process.env.MBOSS_DEPLOYMENT_CHECK === '1') {
    const cookies = await page.context().cookies()
    expect(cookies.some(cookie => cookie.name === 'sessionid')).toBe(true)
    expect(cookies.filter(cookie => ['sessionid', 'csrftoken'].includes(cookie.name)).every(cookie => cookie.secure && cookie.httpOnly)).toBe(true)
  }
  await expect(page.getByRole('heading', { name: '你好，联验管理员' })).toBeVisible()
  await expect(page.getByText('服务在线', { exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: '你好，联验管理员' })).toBeVisible()
  // 重做导航后仍允许键盘用户直接跳到内容区，不能困在侧栏。
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: '跳到主要内容' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('#main-content')).toBeFocused()
  await page.screenshot({ path: '../.cache/frontend-preview/workspace.png', fullPage: true })
  expect(await page.evaluate(() => Object.keys(localStorage))).toEqual([])
  const account = page.getByRole('button', { name: '账号菜单', exact: true })
  await account.press('Enter')
  await expect(page.getByRole('button', { name: '退出登录', exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(account).toHaveAttribute('aria-expanded', 'false')
  await expect(account).toBeFocused()
  await logout(page)
  await expect(page).toHaveURL(/\/login$/)
  await page.goto('/roles')
  await expect(page).toHaveURL(/\/login$/)
})

test('普通账号强制改密、路由拒绝和后端拒绝', async ({ page }) => {
  await login(page, 'browser_member', memberPassword)
  await expect(page).toHaveURL(/\/password$/)
  await page.getByLabel('当前密码', { exact: true }).fill(memberPassword)
  await page.getByLabel('新密码', { exact: true }).fill(newPassword)
  await page.getByLabel('确认新密码', { exact: true }).fill(newPassword)
  await page.getByRole('button', { name: '保存新密码' }).click()
  await expect(page.getByRole('heading', { name: '你好，联验成员' })).toBeVisible()
  await expect(mainNav(page).getByRole('button', { name: '平台设置', exact: true })).toHaveCount(0)
  await page.goto('/accounts')
  await expect(page).toHaveURL(/\/$/)
  const response = await page.request.get('/api/core/accounts/')
  expect(response.status()).toBe(403)
  await expect(page.getByText('暂无可用业务入口。开通后将在这里显示。')).toBeVisible()
})

test('系统名称直达分组首页，移动端可直接选择业务入口', async ({page}) => {
  await login(page)
  const main = page.getByRole('main')
  for (const [system,group,entry,path] of [
    ['项目管理','项目与团队','项目档案','/pm/projects'],
    ['人力资源','组织与人员','员工花名册','/hr/employees'],
    ['财务管理','应收与回款','回款记录','/finance/receipts'],
  ]) {
    await mainNav(page).getByRole('link',{name:system,exact:true}).click()
    const item = main.getByRole('region',{name:group}).getByRole('link',{name:entry,exact:true})
    await expect(item).toHaveAttribute('href',path)
    await item.click()
    await expect(page).toHaveURL(new RegExp(path+'$'))
  }
  await page.setViewportSize({width:375,height:760})
  await page.goto('/pm')
  await main.getByRole('region',{name:'排班与实播'}).getByRole('link',{name:'排班',exact:true}).click()
  await expect(page).toHaveURL(/\/pm\/shifts$/)
})

test('桌面分组可键盘开合，折叠侧栏仍能直达业务页', async ({ page }) => {
  await login(page)
  const nav = mainNav(page)
  const people = nav.getByRole('button', { name: '人力资源', exact: true })
  const projects = nav.getByRole('button', { name: '项目管理', exact: true })
  const departments = nav.getByRole('link', { name: '组织部门', exact: true })
  await expandSystem(page, '人力资源')
  await people.press('Space')
  await expect(people).toHaveAttribute('aria-expanded', 'false')
  await expect(departments).toBeHidden()
  await people.press('Enter')
  await expect(departments).toBeVisible()
  await projects.click()
  await expect(projects).toHaveAttribute('aria-expanded', 'true')
  await expect(people).toHaveAttribute('aria-expanded', 'false')
  await expect(page).toHaveURL(/\/$/)

  // 首页卡片仍可进入概览。折叠后，系统按钮只控制浮层，选定子项才跳转。
  await page.getByRole('main').locator('a[href="/hr"]').click()
  await expect(page).toHaveURL(/\/hr$/)
  await page.getByRole('button', { name: '收起侧栏', exact: true }).click()
  const expand = page.getByRole('button', { name: '展开侧栏', exact: true })
  await expect(expand).toBeVisible()
  await page.reload()
  await expect(expand).toBeVisible()
  await people.click()
  await expect(departments).toBeVisible()
  await departments.press('Escape')
  await expect(departments).toBeHidden()
  await expect(people).toBeFocused()
  await people.click()
  await expect(departments).toBeVisible()
  await page.getByRole('heading', { name: '人力资源', exact: true }).click()
  await expect(departments).toBeHidden()
  await openEntry(page, '人力资源', '组织部门')
  await expect(page).toHaveURL(/\/hr\/departments$/)
  await expect(departments).toBeHidden()
  await expand.click()
  await expect(departments).toHaveAttribute('aria-current', 'page')
})

test('部门与账号创建、错误反馈、角色成员及完整授权往返', async ({ page }) => {
  await login(page)
  await openEntry(page, '平台设置', '部门管理')
  await page.getByRole('button', { name: '＋ 新建部门' }).click()
  await page.getByLabel('部门名称', { exact: true }).fill('浏览器新部门')
  await page.getByLabel('部门编码', { exact: true }).fill('browser_new')
  await page.getByRole('button', { name: '保存部门', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: '浏览器新部门' })).toBeVisible()
  // 重复编码必须反馈失败，不能因为前端提交完毕就显示成功。
  await page.getByRole('button', { name: '＋ 新建部门' }).click()
  await page.getByLabel('部门名称', { exact: true }).fill('重复编码部门')
  await page.getByLabel('部门编码', { exact: true }).fill('browser_new')
  await page.getByRole('button', { name: '保存部门', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('未通过校验')
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await openEntry(page, '平台设置', '账号管理')
  await page.getByRole('button', { name: '＋ 新建账号' }).click()
  await page.getByLabel('账号登录名', { exact: true }).fill('browser_created')
  await page.getByLabel('显示名称', { exact: true }).fill('新建联验账号')
  await page.getByLabel('初始密码', { exact: true }).fill(newPassword)
  await page.getByRole('button', { name: '保存账号', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: 'browser_created' })).toBeVisible()
  await openEntry(page, '平台设置', '角色与权限')
  await page.getByRole('button', { name: '＋ 新建角色' }).click()
  await page.getByLabel('角色名称', { exact: true }).fill('浏览器管理角色')
  await page.getByLabel('角色编码', { exact: true }).fill('browser_manager')
  await page.getByRole('button', { name: '创建角色', exact: true }).click()
  await configureRole(page, '浏览器管理角色')
  await page.getByRole('tab', { name: '动作与字段' }).click()
  await page.getByRole('button', { name: '＋ 添加动作授权' }).click()
  await page.getByRole('combobox', { name: '授权动作 1' }).fill('维护普通角色元信息')
  await page.getByTitle('维护普通角色元信息 · rbac.role', { exact: true }).click()
  await page.getByLabel('名称允许写入 1', { exact: true }).check()
  await page.getByRole('button', { name: '保存全部授权' }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(page.getByText('配置已保存', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '角色成员' }).click()
  // 按登录名搜索成员，覆盖候选账号超过下拉可见条数的情形。
  const memberSearch = page.getByRole('combobox', { name: '选择账号' })
  await memberSearch.click()
  await memberSearch.fill('browser_created')
  await page.locator('.ant-select-dropdown:visible').getByTitle('新建联验账号 (browser_created)', { exact: true }).click()
  await page.getByRole('button', { name: '添加成员', exact: true }).click()
  await expect(page.locator('.member-list')).toContainText('browser_created')
  await page.getByRole('button', { name: '移除成员', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(page.getByText('暂无角色成员', { exact: true })).toBeVisible()
})

test('角色菜单的 Escape 先收起选项并保留未保存的授权', async ({ page }) => {
  await login(page)
  await openEntry(page, '平台设置', '角色与权限')
  const role = page.getByRole('row').filter({ hasText: '部门只读联验' })
  await role.getByRole('button', { name: '配置角色' }).click()
  const drawer = page.locator('.ant-drawer-content:visible')
  await drawer.getByRole('tab', { name: '动作与字段' }).click()
  const menu = drawer.getByRole('combobox', { name: '菜单入口' })
  await drawer.locator('.ant-select-multiple .ant-select-selector').click()
  await menu.fill('hr.position.menu.manage')
  await page.locator('.ant-select-dropdown:visible').getByTitle('岗位', { exact: true }).click()
  await expect(menu).toHaveAttribute('aria-expanded', 'true')
  await menu.press('Escape')
  await expect(menu).toHaveAttribute('aria-expanded', 'false')
  await expect(menu).toBeFocused()
  await expect(drawer.locator('.ant-select-selection-item-content').filter({ hasText: /^岗位$/ })).toBeVisible()
  await menu.press('Escape')
  await expect(drawer).toHaveCount(0)
})

test('模块启停可恢复，并读取后端当前状态', async ({ page }) => {
  await login(page)
  await openEntry(page, '平台设置', '模块管理')
  const module = page.locator('.module-card').filter({ has: page.getByRole('heading', { name: '权限管理', exact: true }) })
  await module.getByRole('button', { name: '停用模块', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(module.getByText('已停用', { exact: true })).toBeVisible()
  await module.getByRole('button', { name: '启用模块', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(module.getByText('已启用', { exact: true })).toBeVisible()
})

test('管理委派的配置、读取和回收', async ({ page }) => {
  await login(page)
  await openEntry(page, '平台设置', '角色与权限')
  await page.getByRole('button', { name: '＋ 新建角色' }).click()
  await page.getByLabel('角色名称', { exact: true }).fill('浏览器普通角色')
  await page.getByLabel('角色编码', { exact: true }).fill('browser_ordinary')
  await page.getByRole('checkbox', { name: '受保护角色（用于承载敏感权限）' }).uncheck()
  await page.getByRole('button', { name: '创建角色', exact: true }).click()
  await configureRole(page, '浏览器管理角色')
  await page.getByRole('tab', { name: '动作与字段' }).click()
  await expect(page.getByLabel('名称允许写入 1', { exact: true })).toBeChecked()
  await page.getByRole('tab', { name: '管理委派' }).click()
  await page.getByRole('combobox', { name: '目标普通角色', exact: true }).press('ArrowDown')
  await page.getByTitle('浏览器普通角色', { exact: true }).click()
  await page.getByRole('checkbox', { name: '可分配成员', exact: true }).check()
  await page.getByRole('button', { name: '保存委派', exact: true }).click()
  await expect(page.locator('.member-list')).toContainText('浏览器普通角色')
  await page.screenshot({ path: '../.cache/frontend-preview/role-delegation.png', fullPage: true })
  await page.getByRole('button', { name: '撤回委派', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(page.getByText('暂无管理委派', { exact: true })).toBeVisible()
})

test('重置密码后旧浏览器会话立即失效', async ({ page, browser }) => {
  const context = await browser.newContext()
  const memberPage = await context.newPage()
  try {
    await login(memberPage, 'browser_member', newPassword)
    await expect(memberPage.getByRole('heading', { name: '你好，联验成员' })).toBeVisible()
    await login(page)
    await openEntry(page, '平台设置', '账号管理')
    await page.getByRole('row').filter({ hasText: 'browser_member' }).getByRole('button', { name: '重置密码' }).click()
    await page.getByLabel('初始密码', { exact: true }).fill(memberPassword)
    await page.getByRole('button', { name: '保存账号', exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await memberPage.reload()
    await expect(memberPage).toHaveURL(/\/login$/)
  } finally { await context.close() }
})

test('登记确认应收，以同一截至日期核对列表与详情的账龄', async ({page}) => {
  await login(page)
  await openEntry(page, '财务管理', '正式应收')
  await page.getByRole('button',{name:'登记应收'}).click()
  const form = page.getByRole('dialog')
  await form.locator('#business-project_id').click()
  await page.getByTitle('联验应收项目 · EDGE-P',{exact:true}).click()
  await form.locator('#business-receivable_no').fill('AR-EDGE')
  await form.locator('#business-amount').fill('1000')
  await form.locator('#business-recognized_on').fill('2026-06-01')
  await form.locator('#business-due_on').fill('2026-06-30')
  await form.locator('#business-source_record_key').fill('ORIGIN-EDGE')
  await form.getByRole('button',{name:'提交',exact:true}).click()
  const row = page.getByRole('row').filter({hasText:'AR-EDGE'})
  await row.getByRole('button',{name:'确认',exact:true}).click()
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(row.getByText('已确认',{exact:true})).toBeVisible()
  const query = page.waitForResponse(r=>r.url().includes('/api/finance/receivables/?') && r.url().includes('as_of=2026-07-01'))
  await page.getByLabel('截至日期（留空取今天）').fill('2026-07-01')
  expect((await query).status()).toBe(200)
  await expect(row.getByText('逾期 1～30 天',{exact:true})).toBeVisible()
  await expect(row.getByRole('cell',{name:'30',exact:true})).toBeVisible()
  await row.getByRole('button',{name:'查看详情'}).click()
  const drawer = page.locator('.ant-drawer')
  await expect(drawer.getByText('截至2026-07-01',{exact:true})).toBeVisible()
  await expect(drawer.getByText('逾期 1～30 天',{exact:true})).toBeVisible()
})

test('窄屏登录与工作台可用且无页面横向溢出', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 390, height: 844 })
  await login(page)
  await expect(page.getByRole('heading', { name: '你好，联验管理员' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: '../.cache/frontend-preview/mobile.png', fullPage: true })
  await expect(mainNav(page)).toBeHidden()
  const openNav = page.getByRole('button', { name: '打开导航', exact: true })
  await openNav.click()
  await expect(mainNav(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(mainNav(page)).toBeHidden()
  await expect(openNav).toBeFocused()
  await openNav.click()
  await openEntry(page, '平台设置', '账号管理')
  await expect(page.getByRole('heading', { name: '账号管理', exact: true })).toBeVisible()
  await expect(mainNav(page)).toBeHidden()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  // 同一个已登录窗口从分屏拉宽到桌面，滚动仍留在列表内部。
  for (const width of [320, 375, 768, 1024, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  }
  await page.screenshot({ path: '../.cache/frontend-preview/accounts.png', fullPage: true })
})

test('分屏填写报销时缩放窗口仍可编辑和取消', async ({page}) => {
  await login(page)
  await openEntry(page,'财务管理','费用报销')
  await page.getByRole('button',{name:'填写报销单',exact:true}).click()
  const dialog=page.getByRole('dialog')
  const company=dialog.locator('#business-company_name')
  await company.fill('窗口适配联验')
  for(const viewport of [{width:768,height:600},{width:320,height:568},{width:844,height:390}]) {
    await page.setViewportSize(viewport)
    await expect(company).toHaveValue('窗口适配联验')
    await expect(dialog.locator('input[id$="-amount"]').first()).toBeEnabled()
    const box=await dialog.boundingBox()
    expect(box).not.toBeNull()
    expect(box!.x).toBeGreaterThanOrEqual(-1)
    expect(box!.x+box!.width).toBeLessThanOrEqual(viewport.width+1)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  }
  await dialog.getByRole('button',{name:'取消',exact:true}).click()
  await expect(dialog).toBeHidden()
})

test('普通委派页面维护元信息和成员，并保留读取与写入边界', async ({ page }) => {
  const requested: string[] = []
  page.on('request', request => { if (request.method() === 'GET') requested.push(new URL(request.url()).pathname) })
  await login(page, 'browser_delegate', delegatePassword)
  await openEntry(page, '平台设置', '受限角色管理')
  await expect(mainNav(page).getByRole('link', { name: '账号管理', exact: true })).toHaveCount(0)
  await page.getByRole('row').filter({ hasText: '委派演示角色' }).getByRole('button', { name: '查看与管理' }).click()
  await expect(page.getByLabel('角色说明', { exact: true })).toBeDisabled()
  await expect(page.getByRole('checkbox', { name: '启用角色' })).toBeDisabled()
  await page.getByLabel('角色名称', { exact: true }).fill('委派已修改')
  await page.getByRole('tab', { name: '添加成员', exact: true }).click()
  await page.getByRole('button', { name: '继续编辑', exact: true }).click()
  await expect(page.getByLabel('角色名称', { exact: true })).toHaveValue('委派已修改')
  await page.getByRole('button', { name: '保存角色信息' }).click()
  await expect(page.getByText('角色信息已保存', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '添加成员', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: '可分配成员' })).toBeVisible()
  await expect(page.getByText('范围外成员', { exact: true })).toHaveCount(0)
  await expect(page.getByText('联验管理员', { exact: true })).toHaveCount(0)
  await page.getByRole('row').filter({ hasText: '可分配成员' }).getByRole('button', { name: '添加成员', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(page.getByText('成员已添加', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '角色成员', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: '可分配成员' })).toBeVisible()
  // 视觉证据等待加载遮罩与成功通知退出，避免把过渡状态当成最终样式。
  await expect(page.locator('.ant-spin-blur')).toHaveCount(0)
  await expect(page.locator('.ant-message-notice')).toHaveCount(0)
  await page.screenshot({ path: '../.cache/frontend-preview/delegated-members.png', fullPage: true })
  await page.getByRole('button', { name: '移除成员', exact: true }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(page.getByText('成员已移除', { exact: true })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: '可分配成员' })).toHaveCount(0)
  await page.locator('.ant-drawer-close').click()
  await page.getByRole('row').filter({ hasText: '只读演示角色' }).getByRole('button', { name: '查看与管理' }).click()
  await expect(page.getByLabel('角色名称', { exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: '保存角色信息' })).toHaveCount(0)
  expect(requested).not.toContain('/api/core/accounts/')
  expect(requested).not.toContain('/api/rbac/roles/')
  expect(requested).not.toContain('/api/rbac/permissions/')
  await page.setViewportSize({ width: 375, height: 900 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('后台撤回委派和菜单后，旧页面清除详情并退出受限入口', async ({ page, browser }) => {
  await login(page, 'browser_delegate', delegatePassword)
  await page.goto('/delegated-roles')
  const roles = await (await page.request.get('/api/rbac/delegated-roles/')).json()
  const target = roles.results.find((item: { name: string }) => item.name === '委派已修改')
  expect(target).toBeTruthy()
  await page.getByRole('row').filter({ hasText: '委派已修改' }).getByRole('button', { name: '查看与管理' }).click()
  await expect(page.getByLabel('角色名称', { exact: true })).toBeVisible()
  await page.getByLabel('角色名称', { exact: true }).fill('撤权前未保存的修改')
  const admin = await browser.newContext()
  try {
    const adminPage = await admin.newPage()
    await login(adminPage)
    const all = await (await adminPage.request.get('/api/rbac/roles/')).json()
    const manager = all.results.find((item: { code: string }) => item.code === 'browser_delegate_manager')
    const csrf = await (await adminPage.request.get('/api/core/auth/csrf/')).json()
    const revoke = await adminPage.request.put(`/api/rbac/roles/${manager.id}/delegations/${target.id}/`, {
      // HTTPS 下直接 API 请求也须模拟浏览器的同源 Origin，不能只依靠 token。
      data: { can_assign: false, can_edit: false }, headers: { 'X-CSRFToken': csrf.csrf_token, Origin: new URL(adminPage.url()).origin },
    })
    expect(revoke.status()).toBe(204)
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByLabel('角色名称', { exact: true })).toHaveCount(0)
    await expect(page.locator('.ant-drawer').getByRole('alert')).toBeVisible()
    expect((await page.request.get(`/api/rbac/delegated-roles/${target.id}/candidates/`)).status()).toBe(403)
    const revokeAll = await adminPage.request.put(`/api/rbac/roles/${manager.id}/authorizations/`, {
      data: { grants: [], menus: [] }, headers: { 'X-CSRFToken': csrf.csrf_token, Origin: new URL(adminPage.url()).origin },
    })
    expect(revokeAll.status()).toBe(204)
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page).toHaveURL(/\/$/)
    await expect(mainNav(page).getByRole('button', { name: '平台设置', exact: true })).toHaveCount(0)
  } finally { await admin.close() }
})

test('字典类型与选项维护、停用恢复和审计查询', async ({ page }) => {
  const unresolved: string[] = []
  page.on('console', entry => { if (entry.text().includes('Failed to resolve component')) unresolved.push(entry.text()) })
  await login(page)
  await openEntry(page, '平台设置', '数据字典')
  await page.getByRole('button', { name: '新建类型', exact: true }).click()
  await page.getByLabel('编码', { exact: true }).fill('browser_channel')
  await page.getByLabel('名称', { exact: true }).fill('渠道类型')
  await page.getByRole('button', { name: '保存字典', exact: true }).click()
  const row = page.getByRole('row').filter({ hasText: '渠道类型' })
  await expect(row).toBeVisible()
  await row.getByRole('link', { name: '管理选项' }).click()
  await page.getByRole('button', { name: '新建选项', exact: true }).click()
  await page.getByLabel('编码', { exact: true }).fill('online')
  await page.getByLabel('名称', { exact: true }).fill('线上渠道')
  await page.getByRole('button', { name: '保存字典', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: '线上渠道' })).toBeVisible()
  await page.getByRole('row').filter({ hasText: '线上渠道' }).getByRole('button', { name: '编辑', exact: true }).click()
  await expect(page.getByLabel('编码', { exact: true })).toBeDisabled()
  await page.getByLabel('名称', { exact: true }).fill('线上渠道更新')
  await page.locator('.ant-drawer-close').click()
  await page.getByRole('button', { name: '继续编辑', exact: true }).click()
  await page.getByRole('button', { name: '保存字典', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: '线上渠道更新' })).toBeVisible()
  await page.getByRole('link', { name: '返回字典类型' }).click()
  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await page.getByRole('switch', { name: '启用', exact: true }).click()
  await page.getByRole('button', { name: '保存字典', exact: true }).click()
  await page.getByRole('button', { name: '确认修改', exact: true }).click()
  await expect(row.getByText('已停用', { exact: true })).toBeVisible()
  await row.getByRole('link', { name: '管理选项' }).click()
  await expect(page.getByRole('row').filter({ hasText: '线上渠道更新' })).toBeVisible()
  await expect(page.getByRole('button', { name: '新建选项', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '编辑', exact: true })).toHaveCount(0)
  await page.getByRole('link', { name: '返回字典类型' }).click()
  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await page.getByRole('switch', { name: '启用', exact: true }).click()
  await page.getByRole('button', { name: '保存字典', exact: true }).click()
  await page.getByRole('button', { name: '确认修改', exact: true }).click()
  await expect(row.getByText('有效', { exact: true })).toBeVisible()
  await expect(page.locator('.ant-message-notice')).toHaveCount(0)
  await page.screenshot({ path: '../.cache/frontend-preview/dictionaries.png', fullPage: true })
  await openEntry(page, '平台设置', '安全审计')
  await page.getByLabel('动作编码（精确匹配）').fill('dictionary.create')
  const filtered = page.waitForResponse(response => response.url().includes('/api/infra/audit/?action=dictionary.create') && response.request().method() === 'GET')
  await page.getByRole('button', { name: '查询审计', exact: true }).click()
  expect((await filtered).status()).toBe(200)
  await expect(page.getByRole('row')).toHaveCount(3)
  await expect(page.getByRole('cell', { name: 'dictionary.create', exact: true })).toHaveCount(2)
  await expect(page.getByRole('button', { name: '重置筛选', exact: true })).toBeEnabled()
  await expect(page.locator('.ant-spin-blur')).toHaveCount(0)
  await page.screenshot({ path: '../.cache/frontend-preview/audit.png', fullPage: true })
  await page.setViewportSize({ width: 375, height: 900 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: '../.cache/frontend-preview/audit-mobile.png', fullPage: true })
  expect(unresolved).toEqual([])
})

test('私有文件真实上传下载、窄屏列表与撤销旧地址', async ({ page }) => {
  await login(page)
  await openEntry(page, '平台设置', '私有文件')
  const content = Buffer.from('private file roundtrip\n', 'utf8')
  await page.getByLabel('选择文件', { exact: true }).setInputFiles({ name: '联验文件.txt', mimeType: 'text/plain', buffer: content })
  await mainNav(page).getByRole('link', { name: '工作台', exact: true }).click()
  await page.getByRole('button', { name: '继续操作', exact: true }).click()
  const uploaded = page.waitForResponse(response => response.url().endsWith('/api/infra/files/') && response.request().method() === 'POST')
  await page.getByRole('button', { name: '上传文件', exact: true }).click()
  expect((await uploaded).status()).toBe(204)
  const row = page.getByRole('row').filter({ hasText: '联验文件.txt' })
  await expect(row).toBeVisible()
  const downloadEvent = page.waitForEvent('download')
  await row.getByRole('button', { name: '下载', exact: true }).click()
  const download = await downloadEvent
  expect(download.suggestedFilename()).toBe('联验文件.txt')
  const stream = await download.createReadStream()
  const chunks: Buffer[] = []
  for await (const chunk of stream!) chunks.push(Buffer.from(chunk))
  expect(Buffer.concat(chunks)).toEqual(content)
  await expect(page.locator('.ant-message-notice')).toHaveCount(0)
  await page.screenshot({ path: '../.cache/frontend-preview/files.png', fullPage: true })
  await page.setViewportSize({ width: 375, height: 900 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: '../.cache/frontend-preview/files-mobile.png', fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  const listed = await (await page.request.get('/api/infra/files/')).json()
  const id = listed.results[0].id
  await row.getByRole('button', { name: '撤销', exact: true }).click()
  await page.getByRole('button', { name: '确认撤销', exact: true }).click()
  await expect(row).toHaveCount(0)
  expect((await page.request.get(`/api/infra/files/${id}/download/`)).status()).toBe(403)
})

test('未授权账号拒绝公共资源，模块停用后旧页退出并拒绝旧 API', async ({ page }) => {
  await login(page, 'browser_delegate', delegatePassword)
  for (const path of ['/api/infra/dictionaries/', '/api/infra/audit/', '/api/infra/files/']) expect((await page.request.get(path)).status()).toBe(403)
  await page.goto('/audit'); await expect(page).toHaveURL(/\/$/)
  await logout(page)
  await expect(page).toHaveURL(/\/login$/)
  await login(page)
  await page.goto('/audit')
  await expect(page.getByRole('heading', { name: '安全审计', exact: true })).toBeVisible()
  const csrf = await (await page.request.get('/api/core/auth/csrf/')).json()
  const response = await page.request.patch('/api/rbac/modules/infra/', { data: { enabled: false }, headers: { 'X-CSRFToken': csrf.csrf_token, Origin: new URL(page.url()).origin } })
  expect(response.status()).toBe(204)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page).toHaveURL(/\/$/)
  await expandSystem(page, '平台设置')
  await expect(mainNav(page).getByRole('link', { name: '安全审计', exact: true })).toHaveCount(0)
  expect((await page.request.get('/api/infra/audit/')).status()).toBe(403)
  expect((await page.request.get('/api/infra/dictionaries/')).status()).toBe(403)
  expect((await page.request.get('/api/infra/files/')).status()).toBe(403)
})

test('统一登录可切四区，按账号分配并限制系统角色', async ({page,browser}) => {
  await login(page)
  await expect(page.getByRole('heading',{name:'我的系统'})).toBeVisible()
  for (const name of ['人力资源','项目管理','财务管理','平台设置']) {
    await mainNav(page).getByRole('link',{name,exact:true}).click()
    await expect(page.getByRole('heading',{name,level:1,exact:true})).toBeVisible()
  }
  await openEntry(page, '人力资源', '工资结果')
  const payrollFilters = page.getByRole('form', { name: '工资结果筛选' })
  const sexFilter = payrollFilters.getByRole('combobox', { name: '性别', exact: true })
  await expect(sexFilter.locator('option:checked')).toHaveText('全部')
  await sexFilter.selectOption('F')
  await payrollFilters.getByRole('button', { name: '清除筛选' }).click()
  await expect(sexFilter.locator('option:checked')).toHaveText('全部')
  await page.getByLabel('所属月份').fill('2026-09')
  await expect(page.getByRole('alert')).toHaveCount(0)
  for (const name of ['项目经营读数','月度经营指标','项目月结']) {
    await openEntry(page, '项目管理', name)
    await expect(page.getByRole('heading',{name,exact:true})).toBeVisible()
    if (name === '项目经营读数') {
      await page.getByRole('button',{name:'录入经营读数',exact:true}).click()
      await expect(page.getByRole('dialog').getByLabel('GMV（元）',{exact:true})).toBeVisible()
      await page.getByRole('button',{name:'取消',exact:true}).click()
    }
  }
  await openEntry(page, '人力资源', '组织部门')
  await page.getByRole('button',{name:'新建部门',exact:true}).click()
  const form=page.getByRole('dialog')
  await form.locator('#business-code').fill('workbench-edge')
  await form.locator('#business-name').fill('统一入口联验部')
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(page.getByRole('row').filter({hasText:'统一入口联验部'})).toBeVisible()

  await openEntry(page, '平台设置', '账号管理')
  await page.getByRole('row').filter({hasText:'browser_hr_reader'}).getByRole('button',{name:'分配角色'}).click()
  const roles=page.getByRole('dialog')
  await roles.getByLabel('部门只读联验',{exact:true}).check()
  const systemFilter = page.getByRole('combobox', { name: '系统筛选', exact: true })
  // 鼠标用户点击可见的选择框。键盘关闭选项时应保留弹窗及勾选状态。
  const filterTrigger = roles.locator('.ant-select').filter({ has: systemFilter }).locator('.ant-select-selector')
  await filterTrigger.click()
  await expect(systemFilter).toHaveAttribute('aria-expanded', 'true')
  await systemFilter.press('Escape')
  await expect(systemFilter).toHaveAttribute('aria-expanded', 'false')
  await expect(roles.getByLabel('部门只读联验', { exact: true })).toBeChecked()
  for (const area of ['项目管理','财务管理']) {
    await filterTrigger.click()
    await expect(systemFilter).toHaveAttribute('aria-expanded', 'true')
    await page.locator('.ant-select-dropdown:visible').getByTitle(area, { exact: true }).click()
    await expect(systemFilter).toHaveAttribute('aria-expanded', 'false')
    await expect(roles.getByLabel('项目财务联合查询',{exact:true})).toBeVisible()
    await expect(roles.getByLabel('部门只读联验',{exact:true})).toHaveCount(0)
  }
  await roles.getByRole('button',{name:'保存角色',exact:true}).click()
  await page.getByRole('button',{name:'确定',exact:true}).click()
  await expect(roles).toHaveCount(0)

  const context=await browser.newContext()
  try {
    const reader=await context.newPage()
    await login(reader,'browser_hr_reader',process.env.MBOSS_E2E_HR_READER_PASSWORD!)
    const nav = mainNav(reader)
    await openEntry(reader, '人力资源', '组织部门')
    await expect(reader.getByRole('row').filter({hasText:'统一入口联验部'})).toBeVisible()
    await expect(reader.getByRole('button',{name:'新建部门'})).toHaveCount(0)
    await expect(nav.getByRole('link', { name: '工资结果', exact: true })).toHaveCount(0)
    for (const name of ['项目管理','财务管理','平台设置']) await expect(nav.getByRole('button',{name,exact:true})).toHaveCount(0)
    await reader.goto('/hr/performance-schemes')
    await expect(reader).toHaveURL(/\/$/)
    await reader.goto('/finance/receivables')
    await expect(reader).toHaveURL(/\/$/)
    expect((await reader.request.get('/api/finance/receivables/')).status()).toBe(403)
  } finally { await context.close() }
})

test('直播间台账在宽屏收拢操作列，在手机同屏显示四列并可编辑取消', async ({ page }) => {
  await login(page)
  await openEntry(page, '项目管理', '直播间')
  const dialog = page.getByRole('dialog')
  const name = '直播间宽度联验长名称房间'
  // 仅占用本次隔离库的 18 号房，与独立的项目多选用例分开。
  await page.getByRole('button', { name: '新建直播间', exact: true }).click()
  await dialog.locator('#business-room_code').fill('18')
  await dialog.locator('#business-name').fill(name)
  await dialog.getByRole('button', { name: '提交', exact: true }).click()
  const table = page.getByRole('region', { name: '直播间表格', exact: true })
  const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name, exact: true }) })
  await expect(row.getByRole('cell')).toHaveCount(4)

  for (const width of [1920, 2125]) {
    await page.setViewportSize({ width, height: 900 })
    await expect(row.getByRole('button', { name: '删除误建直播间', exact: true })).toBeVisible()
    const actionCell = row.getByRole('cell').last()
    // 最后一列仅为按钮和两侧内边距留位。防止超宽屏重新出现数百像素的空白。
    const gap = await actionCell.evaluate(cell => {
      const buttons = cell.querySelectorAll('button')
      const bounds = cell.getBoundingClientRect()
      return {
        leading: buttons[0].getBoundingClientRect().left - bounds.left,
        trailing: bounds.right - buttons[buttons.length - 1].getBoundingClientRect().right,
      }
    })
    expect(gap.leading).toBeLessThanOrEqual(32)
    expect(gap.trailing).toBeLessThanOrEqual(32)
  }

  await page.setViewportSize({ width: 320, height: 568 })
  const menu = row.getByRole('button', { name: '操作', exact: true })
  // 测试房间可能在首屏下方。只滚动页面纵轴，四列和操作仍须同时横向可见。
  await row.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - window.innerHeight / 2))
  await expect(menu).toBeInViewport({ ratio: 1 })
  await expect(table.getByRole('columnheader')).toHaveCount(4)
  for (const cell of await row.getByRole('cell').all()) await expect(cell).toBeInViewport({ ratio: 1 })
  expect(await table.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await menu.click()
  await page.getByRole('menuitem', { name: '编辑直播间', exact: true }).click()
  const input = dialog.locator('#business-name')
  await expect(input).toHaveValue(name)
  await input.fill('未保存的房间名')
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(input).toHaveValue('未保存的房间名')
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(row.getByRole('cell', { name, exact: true })).toBeVisible()
})

test('创建项目时 Escape 先关闭直播间多选并保留草稿', async ({ page }) => {
  await login(page)
  // 通过隔离库的正式入口登记两个合法房间，供同一多选框连续选择。
  await openEntry(page, '项目管理', '直播间')
  const dialog = page.getByRole('dialog')
  const roomCodes = ['19', '20']
  for (const code of roomCodes) {
    await page.getByRole('button', { name: '新建直播间', exact: true }).click()
    await dialog.locator('#business-room_code').fill(code)
    await dialog.locator('#business-name').fill('多选联验房间' + code)
    await dialog.getByRole('button', { name: '提交', exact: true }).click()
    await expect(page.getByRole('cell', { name: '多选联验房间' + code, exact: true })).toBeVisible()
  }

  await openEntry(page, '项目管理', '项目档案')
  await page.getByRole('button', { name: '创建项目', exact: true }).click()
  const projectName = dialog.locator('#business-name')
  const rooms = page.locator('#business-room_ids')
  const selector = dialog.locator('.ant-select-selector').filter({ has: rooms })
  const options = page.locator('.ant-select-dropdown').filter({ has: page.locator('#business-room_ids_list') })
  const labels = roomCodes.map(code => '多选联验房间' + code + ' · ' + code)
  await projectName.fill('未提交的项目名称')
  await selector.click()
  for (const label of labels) {
    await options.getByTitle(label, { exact: true }).click()
    await expect(rooms).toHaveAttribute('aria-expanded', 'true')
  }

  // 多选失焦后用键盘重新打开。第一次 Escape 应归还焦点给输入框，第二次才退出父窗。
  await projectName.click()
  await expect(rooms).toHaveAttribute('aria-expanded', 'false')
  await rooms.press('ArrowDown')
  await expect(rooms).toHaveAttribute('aria-expanded', 'true')
  await rooms.press('Escape')
  await expect(rooms).toHaveAttribute('aria-expanded', 'false')
  await expect(rooms).toBeFocused()
  await expect(projectName).toHaveValue('未提交的项目名称')
  for (const label of labels) await expect(selector.getByTitle(label, { exact: true })).toBeVisible()
  await rooms.press('Escape')
  await expect(dialog).toBeHidden()
})
