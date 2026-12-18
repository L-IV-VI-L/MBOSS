/** 隔离账号逐入口核对真实工作台，覆盖常办事项、跨岗位检索和多人角色分配。 */
import { expect, test, type Page } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { businessResources } from '../src/platform/businessResources'

const evidence = '../.cache/workbench-review'
async function login(page: Page, user: string, key: string) {
  await page.goto('/login')
  await page.getByRole('textbox', {name:'登录名',exact:true}).fill(user)
  await page.getByLabel('密码',{exact:true}).fill(process.env[key]!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'我的系统',exact:true})).toBeVisible()
}
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
}
test('四个工作区的授权入口逐页打开，桌面与手机可达', async ({page}) => {
  test.setTimeout(360000)
  const failures: string[] = []
  page.on('pageerror', err => failures.push(err.message))
  page.on('response', res => { if(res.url().includes('/api/') && res.status() >= 500) failures.push(res.status()+' '+new URL(res.url()).pathname) })
  await mkdir(evidence,{recursive:true})
  await login(page,'browser_admin','MBOSS_E2E_ADMIN_PASSWORD')
  await page.screenshot({path:evidence+'/desktop-home.png'})
  const menuData = await (await page.request.get('/api/rbac/menus/')).json()
  const menus = new Set(menuData.menus.map((m: {code: string}) => m.code))
  await page.getByRole('button',{name:'查找功能',exact:true}).click()
  const finder = page.getByRole('dialog',{name:'查找功能'})
  const links = await finder.getByRole('link').evaluateAll(nodes => nodes.map(node => (node as HTMLAnchorElement).pathname))
  const combinedHostReport = menus.has('pm.host_report.menu.manage') && menus.has('pm.host_external_rank.menu.manage')
  const expected = businessResources.filter(row => menus.has(row.menu)
    && !(menus.has('pm.shift.menu.manage') && row.path === '/pm/schedule-releases')
    && !(menus.has('pm.self_gsv.menu.manage') && ['/pm/live-sessions','/pm/participants'].includes(row.path))
    && !(menus.has('pm.live_session.menu.manage') && row.path === '/pm/participants')
    && !(combinedHostReport && row.path === '/pm/host-external-ranks')).map(row => row.path)
  const required = [...expected,'/accounts','/roles','/departments','/modules']
  expect(required.filter(path => !links.includes(path))).toEqual([])
  if (combinedHostReport) {
    expect(links).toContain('/pm/host-report')
    expect(links).not.toContain('/pm/host-external-ranks')
  }
  expect(new Set(links).size).toBe(links.length)
  await finder.getByRole('searchbox').fill('月度出勤')
  await finder.getByRole('searchbox').dispatchEvent('keydown',{key:'Enter',isComposing:true})
  await expect(finder).toBeVisible()
  await finder.getByRole('searchbox').press('Enter')
  await expect(page).toHaveURL(/\/hr\/attendance-months$/)
  await expect(page.locator('#main-content')).toBeFocused()
  await page.waitForLoadState('networkidle')
  await page.screenshot({path:evidence+'/desktop-attendance.png'})
  const visits = ['/hr','/pm','/finance','/platform',...links]
  for(const path of visits) {
    await page.goto(path)
    await expect(page.locator('main h1').first(),path).toBeVisible()
    await page.waitForLoadState('networkidle')
    expect(new URL(page.url()).pathname).toBe(path)
    await expect(page.locator('main .ant-alert-error'),path).toHaveCount(0)
    await noOverflow(page)
  }
  await page.setViewportSize({width:390,height:844})
  await page.goto('/')
  await page.getByRole('button',{name:'打开导航'}).click()
  await expect(page.getByRole('dialog',{name:'工作区导航'})).toBeVisible()
  await page.getByRole('button',{name:'关闭导航'}).click()
  await page.getByRole('button',{name:'查找功能'}).click()
  await finder.getByRole('searchbox').fill('月度对账')
  await finder.getByRole('link',{name:'项目月度对账'}).click()
  await expect(page.locator('main h1')).toHaveText('项目月度对账')
  await page.waitForLoadState('networkidle')
  await noOverflow(page)
  await page.screenshot({path:evidence+'/mobile-reconciliation.png'})
  expect(failures).toEqual([])
  console.log('工作区与功能入口逐页通过',visits.length,'页，其中三系统业务功能',expected.length,'项')
})
test('日常岗位与受委派管理员只看到各自已获准的入口', async ({browser}) => {
  test.setTimeout(120000)
  const profiles = [
    ['browser_round_hr','MBOSS_E2E_ROUND_HR_PASSWORD','/hr/attendance-months'],
    ['browser_round_pm','MBOSS_E2E_ROUND_PM_PASSWORD','/pm/projects'],
    ['browser_round_finance','MBOSS_E2E_ROUND_FINANCE_PASSWORD','/finance/income'],
    ['browser_round_scheduler','MBOSS_E2E_ROUND_SCHEDULER_PASSWORD','/pm/shifts'],
    ['browser_round_tax','MBOSS_E2E_ROUND_TAX_PASSWORD','/hr/payroll-runs'],
    ['browser_delegate','MBOSS_E2E_DELEGATE_PASSWORD','/delegated-roles'],
  ]
  for(const [user,key,path] of profiles) {
    const context = await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL,viewport:{width:390,height:844}})
    try {
      const page = await context.newPage()
      await login(page,user,key)
      const menuData = await (await page.request.get('/api/rbac/menus/')).json()
      const allowed = new Set(menuData.menus.map((menu: {path:string}) => menu.path))
      const shortcuts = await page.locator('.home-task').evaluateAll(nodes=>nodes.map(n=>(n as HTMLAnchorElement).pathname))
      expect(shortcuts.length).toBeGreaterThan(0)
      expect(shortcuts.every(p=>allowed.has(p))).toBe(true)
      await noOverflow(page)
      await page.getByRole('button',{name:'查找功能'}).click()
      const finder = page.getByRole('dialog',{name:'查找功能'})
      const links = await finder.getByRole('link').evaluateAll(nodes=>nodes.map(n=>(n as HTMLAnchorElement).pathname))
      const codes = new Set(menuData.menus.map((menu: {code:string}) => menu.code))
      const derived = [
        {paths:['/hr'], menus:['hr.attendance_month.menu.manage','hr.payroll_run.menu.manage','hr.employee_cost.menu.manage']},
        {paths:['/pm'], menus:['pm.close_review.menu.manage','pm.month_result.menu.manage']},
        {paths:['/finance/income-invoice-analysis','/finance/collections-analysis'], menus:['finance.reconciliation.menu.list']},
        {paths:['/finance/cost-analysis'], menus:['finance.project_labor.menu.list']},
      ]
      for (const group of derived) {
        for (const entry of group.paths) {
          if (group.menus.some(code => codes.has(code))) {
            allowed.add(entry)
            expect(links,user).toContain(entry)
          } else {
            expect(links,user).not.toContain(entry)
          }
        }
      }
      expect(links.filter(link => !allowed.has(link)),user).toEqual([])
      expect(links).toContain(path)
      expect(links).not.toContain('/accounts')
      await finder.locator('a[href="'+path+'"]').click()
      await expect(page.locator('main h1').first()).toBeVisible()
      await expect(page).toHaveURL(new RegExp(path+'$'))
      await noOverflow(page)
    } finally { await context.close() }
  }
})
test('角色成员可以按账号检索、一次添加两人并一次撤回', async ({page}) => {
  await login(page,'browser_admin','MBOSS_E2E_ADMIN_PASSWORD')
  await page.goto('/roles')
  const row = page.getByRole('row').filter({hasText:'委派演示角色'})
  await row.getByRole('button',{name:'配置角色'}).click()
  const drawer=page.getByRole('dialog')
  await drawer.getByRole('tab',{name:'角色成员'}).click()
  const field=drawer.getByRole('combobox',{name:'选择账号'})
  for(const username of ['browser_candidate','browser_member']) {
    if (await field.getAttribute('aria-expanded') !== 'true') await field.click()
    await field.fill(username)
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'('+username+')'}).click()
  }
  await expect(drawer.getByRole('button',{name:'添加 2 位成员'})).toBeVisible()
  await field.press('Escape')
  await expect(drawer).toBeVisible()
  await drawer.getByRole('button',{name:'添加 2 位成员'}).click()
  await page.locator('.ant-popover:visible').getByRole('button',{name:'确定',exact:true}).click()
  const members=drawer.locator('.member-list')
  for(const username of ['browser_candidate','browser_member']) {
    await members.getByRole('checkbox',{name:new RegExp(username)}).check()
  }
  await page.screenshot({path:evidence+'/role-members.png'})
  await drawer.getByRole('button',{name:'移除所选（2）'}).click()
  await page.locator('.ant-popover:visible').getByRole('button',{name:'确定',exact:true}).click()
  await expect(members.getByText('browser_candidate',{exact:true})).toHaveCount(0)
  await expect(members.getByText('browser_member',{exact:true})).toHaveCount(0)
})

test('受委派管理员跨页选择两位本部门成员并统一撤回', async ({page}) => {
  await login(page,'browser_delegate','MBOSS_E2E_DELEGATE_PASSWORD')
  await page.goto('/delegated-roles')
  await page.getByRole('row').filter({hasText:'委派演示角色'}).getByRole('button',{name:'查看与管理'}).click()
  const drawer = page.getByRole('dialog',{name:'委派演示角色'})
  await drawer.getByRole('tab',{name:'添加成员'}).click()
  const choose = (number: string) => drawer.getByRole('checkbox',{name:`选择岗位联验 ${number}`,exact:true})
  await choose('01').check()
  await drawer.locator('.ant-pagination-next:visible button').click()
  await choose('21').check()
  async function confirm(label: string) {
    await drawer.getByRole('button',{name:label,exact:true}).click()
    const done = page.waitForResponse(response => response.url().endsWith('/members/batch/') && response.request().method()==='POST')
    await page.locator('.ant-popover:visible').getByRole('button',{name:'确定',exact:true}).click()
    expect(await (await done).json()).toEqual({changed:2})
  }
  await confirm('添加所选（2）')
  await expect(page.getByText('所选成员已添加',{exact:true})).toBeVisible()
  await drawer.getByRole('tab',{name:'角色成员'}).click()
  await choose('01').check()
  await choose('21').check()
  await confirm('移除所选（2）')
  await expect(choose('01')).toHaveCount(0)
  await expect(choose('21')).toHaveCount(0)
})

// 使用真实隔离账号，只有模拟慢网的那条 GET 被延迟到下一次查询。
test('桌面按多个词查找，中文组词不误跳转，方向键和退出键可恢复焦点', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await login(page, 'browser_admin', 'MBOSS_E2E_ADMIN_PASSWORD')
  await page.keyboard.press('Control+k')
  const finder = page.getByRole('dialog', { name: '查找功能' })
  const field = finder.getByRole('searchbox')
  await expect(field).toBeFocused()
  await field.fill('不存在的功能示例')
  await expect(finder.getByText('没有匹配的功能，请更换关键词。')).toBeVisible()
  await field.fill('月结   项目')
  const first = finder.getByRole('link').first()
  await expect(first).toBeVisible()
  await field.dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await expect(finder).toBeVisible()
  await field.press('ArrowDown')
  await expect(first).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: '查找功能' })).toBeFocused()
  await noOverflow(page)
})

test('桌面花名册切换条件会取消旧查询，清除后显示最新的数据', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await login(page, 'browser_admin', 'MBOSS_E2E_ADMIN_PASSWORD')
  await page.goto('/hr/employees')
  const row = page.locator('tr.ant-table-row').first()
  await expect(row).toBeVisible()
  const form = page.getByRole('form', { name: '花名册筛选' })
  await page.evaluate(() => {
    const original = window.fetch
    window.fetch = (input, init) => {
      const url = new URL(input instanceof Request ? input.url : String(input), location.href)
      if (url.pathname !== '/api/hr/employees/' || url.searchParams.get('search') !== 'slow_example') {
        return original(input, init)
      }
      document.body.dataset.slowList = 'pending'
      return new Promise<Response>((_, reject) => {
        init?.signal?.addEventListener('abort', () => {
          document.body.dataset.slowList = 'cancelled'
          reject(new DOMException('aborted', 'AbortError'))
        }, { once: true })
      })
    }
  })
  await form.getByRole('searchbox').fill('slow_example')
  await form.getByRole('button', { name: '查询', exact: true }).click()
  await expect(page.locator('body')).toHaveAttribute('data-slow-list', 'pending')
  await form.getByRole('button', { name: '清除筛选' }).click()
  await expect(page.locator('body')).toHaveAttribute('data-slow-list', 'cancelled')
  await expect(row).toBeVisible()
  await expect(page.locator('.ant-alert-error')).toHaveCount(0)
  await noOverflow(page)
})
