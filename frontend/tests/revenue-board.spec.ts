/** 从项目管理入口核对跨月收入和财务原单，经理可仅持项目菜单。 */
import { expect, test } from '@playwright/test'

for (const manager of [false, true]) {
  test(manager ? '经理在手机核对项目收入原单' : '财务按部门、项目、状态查业务期收入', async ({ page }, info) => {
    if (manager) await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/login')
    await page.getByRole('textbox', { name: '登录名', exact: true }).fill(manager ? 'browser_revenue_manager' : 'browser_income_finance')
    await page.getByLabel('密码', { exact: true }).fill(
      (manager ? process.env.MBOSS_E2E_REVENUE_MANAGER_PASSWORD : process.env.MBOSS_E2E_INCOME_FINANCE_PASSWORD)!)
    await page.getByRole('button', { name: '登录', exact: true }).click()
    await expect(page).not.toHaveURL(/\/login(?:\?|$)/)
    await page.goto('/pm')
    const reportLink=page.locator('section[aria-label="项目财务分析"]').getByRole('link',{name:'项目收入看板',includeHidden:true})
    await expect(reportLink).toBeAttached()
    if (!await reportLink.isVisible()) await page.getByText('全部项目管理功能',{exact:true}).click()
    await reportLink.click()
    await page.getByLabel('起始结款月').fill('2026-09')
    await page.getByLabel('结束结款月').fill('2026-10')
    await page.getByLabel('结算归属部门').fill('财务一部')
    await page.getByLabel('项目名称').fill('青禾')
    await page.getByLabel('项目状态').selectOption('ONGOING')
    await page.getByRole('button', { name: '查询', exact: true }).click()
    const table = page.getByRole('region', { name: '项目收入结算明细' })
    await expect(table).toContainText('青禾品牌')
    await expect(table).toContainText('7,100.00')
    await expect(page.locator('.metrics')).toContainText('3,550.00')
    await expect(page.getByText('按实际结款日期汇总最终结款金额，月均按所选 2 个自然月计算。')).toBeVisible()
    if (manager) {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
      await expect(table.getByRole('cell', { name: '7,100.00', exact: true })).toBeInViewport()
      await expect(table.getByRole('button', { name: '查看结算' })).toBeInViewport()
    }
    await page.screenshot({ path: info.outputPath(manager ? 'manager-mobile.png' : 'finance-desktop.png'), fullPage: true })
    await table.getByRole('button', { name: '查看结算' }).click()
    const drawer = page.locator('.ant-drawer-content:visible')
    await expect(drawer).toContainText('FIN02-SET-09')
    await expect(drawer).toContainText('7,100.00')
    const sourceChecked = page.waitForResponse(response => /\/api\/finance\/income\/\d+\/$/.test(response.url()) && response.ok())
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await sourceChecked
    await expect(drawer).toContainText('FIN02-SET-09')
    await expect(table).toContainText('青禾品牌')
    await page.keyboard.press('Escape')
    await expect(drawer).toHaveCount(0)
    await page.getByLabel('项目状态').selectOption('ENDED')
    await page.getByRole('button', { name: '查询', exact: true }).click()
    await expect(page.getByText('所选期间和条件下没有可查看的已确认结算。')).toBeVisible()
    await expect(page.locator('.metrics')).toHaveCount(0)
    await page.getByRole('button', { name: '清除筛选' }).click()
    await expect(table).toContainText('青禾品牌')
    await expect(page.getByLabel('起始结款月')).toHaveValue('2026-09')
  })
}
