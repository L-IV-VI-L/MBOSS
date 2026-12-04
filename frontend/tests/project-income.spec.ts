/** 普通财务账号从项目月份查看目标、实绩、收入及截至月底的核销依据。 */
import { expect, test } from '@playwright/test'

test('财务按月份核对项目收入、扣罚和应收原单', async ({ page }) => {
  await page.goto('/login')
  await page.getByRole('textbox', { name:'登录名', exact:true }).fill('browser_income_finance')
  await page.getByLabel('密码', { exact:true }).fill(process.env.MBOSS_E2E_INCOME_FINANCE_PASSWORD!)
  const login = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/api/core/auth/login/'))
  await page.getByRole('button', { name:'登录', exact:true }).click()
  expect((await login).ok()).toBeTruthy()
  const nav = page.getByRole('navigation', {name:'主导航'})
  const finance = nav.getByRole('button', {name:'财务管理', exact:true})
  if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
  await nav.getByRole('link', {name:'项目月收入台账', exact:true}).click()
  await expect(page.getByRole('heading', {name:'项目月收入台账', exact:true})).toBeVisible()
  const month = page.getByLabel('所属月份')
  await month.fill('2026-09')
  const table = page.getByRole('region', {name:'项目月收入台账表格'})
  const project = table.getByRole('row').filter({hasText:'FIN02-P9821'})
  async function value(label:string, expected:string) {
    const index = await table.getByRole('columnheader', {name:label, exact:true}).evaluate(cell =>
      (cell as HTMLTableCellElement).cellIndex)
    await expect(project.getByRole('cell').nth(index)).toHaveText(expected)
  }
  for (const [label, expected] of Object.entries({
    序号:'1', 部门:'品牌财务一部', 项目名称:'青禾品牌', '规划 GSV':'10,000.00', '实际 GSV':'9,250.125',
    规划结款:'8,000.00', 实际结款:'7,100.00', 当月扣罚:'60.50', 确认收入:'7,100.00', 收入状态:'已确认',
  })) await value(label, expected)
  const payment = project.getByRole('cell').filter({has:page.getByText('已回款',{exact:true})})
  await expect(payment.locator('dd')).toHaveText(['1,800.00','5,000.00'])
  await expect(payment).toContainText('部分核销')
  await expect(payment.getByRole('button',{name:'确认回款'})).toHaveCount(0)
  await project.getByRole('button', {name:'查看依据'}).click()
  const drawer = page.locator('.ant-drawer-content:visible')
  for (const document of ['FIN02-SET-09','FIN02-AR-09','FIN02-PEN-9']) await expect(drawer).toContainText(document)
  await expect(drawer).toContainText('2026-09-25')
  await expect(drawer).not.toContainText('2026-10-05')
  await expect(drawer.getByRole('row').filter({hasText:'FIN02-PEN-9'}).getByRole('button',{name:'查看原单'})).toHaveCount(0)
  for (const [type, document, title] of [
    ['已确认结算','FIN02-SET-09','结算收入台账详情'],
    ['正式应收','FIN02-AR-09','正式应收详情'],
    ['到账凭据','FIN02-CASH-9','回款记录详情'],
  ]) {
    const original = drawer.getByRole('row').filter({has:page.getByRole('cell',{name:type,exact:true})})
      .filter({hasText:document}).getByRole('button',{name:'查看原单'})
    await original.click()
    await expect(drawer).toContainText(title)
    await expect(drawer).toContainText(document)
    if (type === '正式应收') {
      await expect(drawer).toContainText('截至 2026-09-30')
      await expect(drawer).toContainText('5000.00')
      await expect(drawer).not.toContainText('2026-10-05')
    }
    await drawer.getByRole('button',{name:'返回项目月收入依据'}).click()
    await expect(original).toBeFocused()
    await expect(drawer).toContainText('FIN02-P9821')
    await expect(month).toHaveValue('2026-09')
  }
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await page.setViewportSize({width:390,height:844})
  await month.fill('2026-10')
  await value('当月扣罚','0.00')
  await value('实际结款','—')
  await value('收入状态','待确认')
  // 宽表在自己的滚动区域内接受键盘操作，窄屏上也可以打开本月依据。
  await table.focus()
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => table.evaluate(e => e.scrollLeft)).toBeGreaterThan(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy()
  await project.getByRole('button', {name:'查看依据'}).click()
  await expect(drawer).toContainText('FIN02-PEN-10')
  await expect(drawer).not.toContainText('FIN02-SET-09')
})
