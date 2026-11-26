/** 三个普通账号分别从正式菜单查看班次、本人业绩和部门范围。 */
import { expect, test, type BrowserContext, type Page } from '@playwright/test'

async function login(page:Page, name:'control'|'host'|'manager') {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('scope_'+name)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_SCOPE_'+name.toUpperCase()]!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const module=nav.getByRole('button',{name:'项目管理',exact:true})
  await expect(module).toBeVisible()
  if (await module.getAttribute('aria-expanded')!=='true') await module.click()
  return nav
}

test('部门经理按项目、业务日期、人员和状态查排班，场控查询本人排班', async ({page, browser}) => {
  const nav = await login(page, 'manager')
  await nav.getByRole('link', {name:'排班', exact:true}).click()
  const form = page.getByRole('form', {name:'排班筛选'})
  await form.getByLabel('项目名称').fill(process.env.MBOSS_E2E_SCOPE_PROJECT_NAME!)
  await form.getByLabel('排班人员姓名').fill('场控甲')
  await form.getByLabel('业务日期', {exact:true}).fill('2026-11-03')
  await form.getByLabel('结束日期（可选）').fill('2026-11-04')
  await form.getByLabel('排班状态').selectOption('PUBLISHED')
  const rows = page.getByRole('region', {name:'排班表格'}).locator('tbody tr.ant-table-row[data-row-key]')
  const search = async () => {
    const loaded = page.waitForResponse(r => r.url().includes('/api/pm/shifts/?') && r.request().method() === 'GET')
    await form.getByRole('button', {name:'查询', exact:true}).click()
    const response = await loaded
    expect(response.status()).toBe(200)
    return (await response.json()).count
  }
  expect(await search()).toBe(2)
  await expect(rows).toHaveCount(2)
  const second = page.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SCOPE_SHIFT_B+'"]')
  await expect(second).toContainText(process.env.MBOSS_E2E_SCOPE_PROJECT_NAME!)
  await expect(second.getByRole('cell', {name:'已发布', exact:true})).toBeVisible()
  await second.getByRole('button', {name:'查看班次详情'}).click()
  await expect(page.getByRole('region', {name:'计划参与人员表格'}).getByRole('cell', {name:'排班场控甲'})).toBeVisible()
  await page.getByRole('button', {name:/^Close$|^关闭$/}).click()
  await page.setViewportSize({width:390,height:820})
  await form.getByLabel('排班人员姓名').fill('场控乙')
  expect(await search()).toBe(0)
  await expect(rows).toHaveCount(0)
  await expect(page.getByText('没有符合条件的排班', {exact:true})).toBeVisible()
  await form.getByRole('button', {name:'清除筛选'}).click()
  await expect(second).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)

  const context = await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const mine = await context.newPage()
    const ownNav = await login(mine, 'control')
    await ownNav.getByRole('link', {name:'排班', exact:true}).click()
    const ownForm = mine.getByRole('form', {name:'排班筛选'})
    await expect(ownForm.getByLabel('排班人员姓名')).toHaveCount(0)
    await ownForm.getByLabel('业务日期', {exact:true}).fill('2026-11-04')
    await ownForm.getByRole('button', {name:'查询', exact:true}).click()
    await expect(mine.locator('tbody tr[data-row-key]')).toHaveCount(1)
    await expect(mine.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SCOPE_SHIFT_B+'"]')).toBeVisible()
  } finally { await context.close() }
})

test('场控查看全部已排场次、主播仅见本人业绩、部门经理查看本部门及下属部门',async({browser})=>{
  test.setTimeout(120000)
  const contexts:BrowserContext[]=[]
  async function signed(name:'control'|'host'|'manager') {
    const context=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
    contexts.push(context)
    const page=await context.newPage()
    const nav=await login(page,name)
    return {page,nav}
  }
  function sessionRow(page:Page,key:string) {
    return page.locator('tr[data-row-key="'+process.env['MBOSS_E2E_SCOPE_'+key]+'"]')
  }
  try {
    const control=await signed('control')
    await control.nav.getByRole('link',{name:'实播场次',exact:true}).click()
    await expect(sessionRow(control.page,'SESSION_A')).toBeVisible()
    await expect(sessionRow(control.page,'SESSION_B')).toBeVisible()
    await expect(sessionRow(control.page,'SESSION_C')).toHaveCount(0)
    await sessionRow(control.page,'SESSION_B').getByRole('button',{name:'查看详情'}).click()
    await expect(control.page.getByText('实播场次详情',{exact:true})).toBeVisible()
    await expect(control.page.getByRole('definition').filter({hasText:/^2026-11-04$/})).toBeVisible()
    await control.page.locator('.ant-drawer-close:visible,.ant-modal-close:visible').click()
    await control.nav.getByRole('link',{name:'场次经营区间',exact:true}).click()
    await expect(control.page.getByRole('row').filter({hasText:'SCOPE-B'})).toContainText('820')
    await expect(control.page.getByRole('row').filter({hasText:'SCOPE-C'})).toHaveCount(0)
    const host=await signed('host')
    await host.nav.getByRole('link',{name:'个人业绩归因',exact:true}).click()
    await expect(host.page.locator('tbody')).toContainText('6000')
    await expect(host.page.locator('tbody')).toContainText('12000')
    await expect(host.page.locator('tbody')).not.toContainText('705.000000')
    await expect(host.nav.getByRole('link',{name:'场次经营区间',exact:true})).toHaveCount(0)
    const manager=await signed('manager')
    await manager.nav.getByRole('link',{name:'实播场次',exact:true}).click()
    await expect(sessionRow(manager.page,'ROOT_SESSION')).toBeVisible()
    await expect(sessionRow(manager.page,'SESSION_C')).toBeVisible()
    await expect(sessionRow(manager.page,'OUTSIDE_SESSION')).toHaveCount(0)
    await manager.page.setViewportSize({width:390,height:820})
    await expect(manager.page.getByRole('heading',{name:'实播场次',exact:true})).toBeVisible()
    await control.nav.getByRole('link',{name:'班次违规',exact:true}).click()
    const issue=sessionRow(control.page,'ISSUE_A')
    await expect(issue).toBeVisible()
    await expect(sessionRow(control.page,'ISSUE_C')).toHaveCount(0)
    await issue.getByRole('button',{name:'查看详情'}).click()
    await expect(control.page.getByText('班次违规详情',{exact:true})).toBeVisible()
    await expect(control.page.getByRole('definition').filter({hasText:'班次原始凭据-A'})).toBeVisible()
    await expect(control.page.getByRole('term').filter({hasText:'本次违规次数'})).toBeVisible()
    await expect(control.page.getByRole('definition').filter({hasText:/^警告$/})).toBeVisible()
    await expect(control.page.getByText(/等级处置参考.*同一考核点/)).toBeVisible()
    await expect(host.nav.getByRole('link',{name:'班次违规',exact:true})).toHaveCount(0)
    await manager.page.goto('/pm/violations')
    await expect(manager.page.getByRole('heading',{name:'班次违规',exact:true})).toBeVisible()
    const managerIssue=sessionRow(manager.page,'ISSUE_C')
    await expect(managerIssue).toContainText('5 级')
    await managerIssue.getByRole('button',{name:'查看详情'}).click()
    await expect(manager.page.getByText(/等级处置参考.*停播 1 至 3 天/)).toBeVisible()
    await expect(manager.page.getByRole('definition').filter({hasText:/^1440$/})).toBeVisible()
    await expect(manager.page.getByRole('term').filter({hasText:'本次违规次数'}).locator('+ dd')).toHaveText('—')
  } finally {
    for(const context of contexts) await context.close()
  }
})
