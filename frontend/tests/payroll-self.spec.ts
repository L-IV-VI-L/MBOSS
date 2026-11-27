/** 用同部门两个普通账号，从管理员实际绑定开始，核对本人历史工资和解除后的可见范围。 */
import { expect, test, type Page } from '@playwright/test'

async function login(page:Page, username:string, password:string) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(username)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
}
async function openPayroll(page:Page) {
  const nav=page.getByRole('navigation',{name:'主导航'})
  const group=nav.getByRole('button',{name:'人力资源',exact:true})
  if(await group.getAttribute('aria-expanded')==='false') await group.click()
  await nav.getByRole('link',{name:'工资结果',exact:true}).click()
  await expect(nav.getByRole('link',{name:'员工花名册'})).toHaveCount(0)
}
async function accountForm(page:Page, employee:string, action:string) {
  await page.getByLabel('姓名或工号').fill(employee)
  const loaded=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/hr/employees/' &&
    response.request().method()==='GET' && response.status()===200)
  await page.getByRole('button',{name:'查询',exact:true}).click()
  await loaded
  const row=page.getByRole('row').filter({hasText:employee})
  await expect(row).toBeVisible()
  await expect(row.getByRole('button').first()).toBeVisible()
  const direct=row.getByRole('button',{name:action,exact:true})
  if(await direct.isVisible()) await direct.click()
  else {
    await row.getByRole('button',{name:/更多操作|^操作$/}).click()
    await page.getByRole('menuitem',{name:action,exact:true}).click()
  }
  const dialog=page.getByRole('dialog',{name:action,exact:true})
  await expect(dialog).toContainText(employee)
  return dialog
}

test('管理员按登录名绑定后，同部门员工分别查询自己的确认工资及历史月',async({page,browser})=>{
  test.setTimeout(120000)
  await login(page,'browser_admin',process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  // 先按原工资单核对真实奖扣，两笔在应发中已一并采用。
  await page.goto('/hr/payroll')
  const payrollFilter = page.getByRole('form',{name:'工资结果筛选'})
  await payrollFilter.getByLabel('所属月份').fill('2025-05')
  await payrollFilter.getByLabel('员工姓名').fill('本人查询甲')
  await payrollFilter.getByRole('button',{name:'查询',exact:true}).click()
  const adminRow = page.getByRole('row').filter({hasText:'本人查询甲'})
  await adminRow.getByRole('button',{name:'明细与来源',exact:true}).click()
  const summary = page.getByRole('region',{name:'应发加减项'})
  for (const line of ['出勤工资 1600.00 0.00','奖励 25.31 0.00','扣罚 0.00 25.31','合计 1625.31 25.31']) {
    await expect(summary.getByRole('row',{name:line,exact:true})).toBeVisible()
  }
  await expect(summary).toContainText('1625.31 − 25.31 ＝ 1600.00 元')
  await page.setViewportSize({width:390,height:844})
  const table = summary.getByRole('table')
  expect(await table.evaluate(el=>el.getBoundingClientRect().right<=window.innerWidth)).toBeTruthy()
  await page.setViewportSize({width:1440,height:1000})
  await page.locator('.ant-drawer-content:visible').getByRole('button',{name:/关闭|Close/}).click()
  await page.goto('/hr/employees')
  for(const [name,loginName] of [['本人查询甲','browser_self_a'],['本人查询乙','browser_self_b']]) {
    const form=await accountForm(page,name,'绑定登录账号')
    await expect(form).toContainText('当前绑定：未绑定')
    await form.getByLabel('登录名或显示名称').fill('员工同名样本')
    await form.getByRole('button',{name:'查找',exact:true}).click()
    if(loginName==='browser_self_a') {
      await expect(form.getByRole('radio')).toHaveCount(2)
      await page.setViewportSize({width:390,height:844})
      expect(await form.evaluate(el=>el.getBoundingClientRect().right<=window.innerWidth)).toBeTruthy()
    } else {
      await expect(form.getByRole('radio',{name:/browser_self_a/})).toHaveCount(0)
    }
    await form.getByRole('radio',{name:loginName+' · 员工同名样本',exact:true}).check()
    await form.getByRole('button',{name:'确认绑定'}).click()
    await expect(form).toBeHidden()
    await expect(page.getByRole('row').filter({hasText:name})).toContainText(loginName)
    await page.setViewportSize({width:1440,height:1000})
  }
  const a=await browser.newContext(), b=await browser.newContext()
  try {
    const first=await a.newPage(), second=await b.newPage()
    await login(first,'browser_self_a',process.env.MBOSS_E2E_SELF_A_PASSWORD!)
    await login(second,'browser_self_b',process.env.MBOSS_E2E_SELF_B_PASSWORD!)
    await openPayroll(first)
    await openPayroll(second)
    const may=first.getByRole('row').filter({hasText:'1480.00'})
    await expect(may).toContainText('本人查询甲')
    await expect(first.getByRole('row').filter({hasText:'1460.00'})).toContainText('本人查询甲')
    await expect(first.getByRole('row').filter({hasText:'本人查询乙'})).toHaveCount(0)
    await expect(second.getByRole('row').filter({hasText:'本人查询甲'})).toHaveCount(0)
    await expect(second.getByRole('row').filter({hasText:'本人查询乙'})).toHaveCount(1)
    await expect(second.getByRole('row').filter({hasText:'本人查询乙'})).toContainText('1880.00')
    const filter=first.getByRole('form',{name:'工资结果筛选'})
    await filter.getByLabel('所属月份').fill('2025-05')
    await filter.getByRole('button',{name:'查询',exact:true}).click()
    await expect(first.getByRole('row').filter({hasText:'1460.00'})).toHaveCount(0)
    await may.getByRole('button',{name:'明细与来源'}).click()
    const drawer=first.locator('.ant-drawer-content:visible')
    await expect(drawer.getByText('确认实发（元）',{exact:true}).locator('+ dd')).toHaveText('1480.00')
    await expect(drawer.getByRole('region',{name:'本笔工资采用的社保账单'})).toHaveCount(0)
    await expect(drawer.getByRole('region',{name:'应发加减项'})).toHaveCount(0)
    const unlink=await accountForm(page,'本人查询甲','解除账号绑定')
    await expect(unlink).toContainText('browser_self_a')
    await unlink.getByRole('button',{name:'确认解除'}).click()
    await expect(unlink).toBeHidden()
    await first.reload()
    await expect(first.getByRole('form',{name:'工资结果筛选'})).toBeVisible()
    await expect(first.getByRole('row').filter({hasText:'本人查询甲'})).toHaveCount(0)
    await second.reload()
    await expect(second.getByRole('row').filter({hasText:'本人查询乙'})).toContainText('1880.00')
    // 在同一绑定表单更换账号，原人和原账号的旧会话分别按新关联读取。
    const replace=await accountForm(page,'本人查询乙','绑定登录账号')
    await expect(replace).toContainText('当前绑定：browser_self_b')
    await replace.getByLabel('登录名或显示名称').fill('browser_self_a')
    await replace.getByRole('button',{name:'查找',exact:true}).click()
    await replace.getByRole('radio',{name:/browser_self_a/}).check()
    await replace.getByRole('button',{name:'确认绑定'}).click()
    await expect(replace).toBeHidden()
    await first.reload()
    await expect(first.getByRole('row').filter({hasText:'本人查询乙'})).toContainText('1880.00')
    await expect(first.getByRole('row').filter({hasText:'本人查询甲'})).toHaveCount(0)
    await second.reload()
    await expect(second.getByRole('form',{name:'工资结果筛选'})).toBeVisible()
    await expect(second.getByRole('row').filter({hasText:'本人查询乙'})).toHaveCount(0)
  } finally {
    await a.close()
    await b.close()
  }
})
