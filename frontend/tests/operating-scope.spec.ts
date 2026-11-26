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
