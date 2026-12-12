/** 普通财务账号从项目月份查看目标、实绩、收入及截至月底的核销依据。 */
import { expect, test } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

test('普通财务从项目月结登记基础成本和比例，重开看金额与依据',async({page},info)=>{
  const desktop=process.env.MBOSS_E2E_JOB_PRESETS==='1'
  if(!desktop) await page.setViewportSize({width:390,height:844})
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('browser_income_finance')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_INCOME_FINANCE_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page).not.toHaveURL(/\/login/)
  await page.goto('/pm/close-reviews')
  await page.getByLabel('所属月份').fill('2026-09')
  const row=page.getByRole('row').filter({hasText:'青禾品牌'})
  const open=async()=>{
    const action=row.getByRole('button',{name:'登记主营成本',exact:true})
    const more=row.getByRole('button',{name:/更多操作|^操作$/})
    await expect(action.or(more).first()).toBeVisible()
    if(await action.isVisible()) await action.click()
    else {await more.click();await page.getByRole('menuitem',{name:'登记主营成本',exact:true}).click()}
    return page.getByRole('dialog',{name:'登记主营成本'})
  }
  await expect(row).toBeVisible()
  const dialog=await open()
  await dialog.getByLabel('基础成本（元）').fill('3000')
  await dialog.getByLabel('支出比例（%）').fill('2')
  await dialog.getByLabel('登记依据').fill('核对项目九月成本表')
  await expect(dialog.getByText('185.00 元',{exact:true})).toBeVisible()
  await expect(dialog.getByText('3,185.00 元',{exact:true})).toBeVisible()
  await dialog.getByRole('button',{name:'保存成本'}).click()
  await expect(dialog).toBeHidden()
  await open()
  await expect(dialog.getByLabel('登记依据')).toHaveValue('核对项目九月成本表')
  await expect(dialog.getByText('3,185.00 元',{exact:true})).toBeVisible()
  if(!desktop) await dialog.screenshot({path:info.outputPath('手机主营成本3185元.png'),animations:'disabled'})
})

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
  await openWorkflowEntry(nav, '项目月收入台账')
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
    序号:'1', 部门:'品牌财务一部', 项目名称:'青禾品牌', '规划 GSV':'10,000.00', '实际 GSV':'9,250.13',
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
  if (process.env.MBOSS_E2E_JOB_PRESETS === '1') {
    await month.fill('2026-10')
    await expect(project.locator('.field-income_status')).toHaveText('待确认')
    await value('当月扣罚', '0.00')
    return
  }
  await page.setViewportSize({width:390,height:844})
  // 手机默认使用双列卡片。核对实际可见的字段，不能依赖视觉隐藏的宽表表头。
  const card = table.locator('tr.ant-table-row').filter({hasText:'FIN02-P9821'})
  const field = (key:string) => card.locator('td.field-'+key)
  await expect(page.getByRole('button',{name:'显示全部字段'})).toBeVisible()
  await expect(field('project_code')).toHaveText('FIN02-P9821')
  await expect(field('penalty_amount')).toHaveText('60.50')
  await expect(field('income_status')).toHaveText('已确认')
  await expect(field('payment_status').locator('dd')).toHaveText(['1,800.00','5,000.00'])
  await month.fill('2026-10')
  await expect(field('penalty_amount')).toHaveAttribute('data-label','当月扣罚')
  await expect(field('penalty_amount')).toHaveText('0.00')
  await expect(field('actual_settlement')).toHaveText('—')
  await expect(field('income_status')).toHaveText('待确认')
  await expect(field('project_code')).toBeVisible()
  expect(await table.evaluate(e => e.scrollWidth <= e.clientWidth + 1)).toBeTruthy()
  await project.getByRole('button', {name:'查看依据'}).click()
  await expect(drawer).toContainText('FIN02-PEN-10')
  await expect(drawer).not.toContainText('FIN02-SET-09')
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  // 切换到全部字段后才是可横向滚动的宽表，月份和原单保持不变。
  await page.getByRole('button',{name:'显示全部字段'}).click()
  await value('当月扣罚','0.00')
  await value('实际结款','—')
  await value('收入状态','待确认')
  await table.focus()
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => table.evaluate(e => e.scrollLeft)).toBeGreaterThan(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy()
  await project.getByRole('button', {name:'查看依据'}).click()
  await expect(drawer).toContainText('FIN02-PEN-10')
  await expect(drawer).not.toContainText('FIN02-SET-09')
})
