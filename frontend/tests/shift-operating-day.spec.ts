import { expect, test } from '@playwright/test'

test('项目排班打开五班经营日报，逐班及全天 ROI 均显示两位小数', async ({ page }) => {
  await page.goto('/login')
  await page.getByLabel('登录名', { exact: true }).fill('browser_shift_report')
  await page.getByLabel('密码', { exact: true }).fill(process.env.MBOSS_E2E_SHIFT_REPORT_PASSWORD!)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  const nav = page.getByRole('navigation', { name: '主导航' })
  const module = nav.getByRole('button', { name: '项目管理', exact: true })
  await expect(module).toBeVisible()
  if (await module.getAttribute('aria-expanded') !== 'true') await module.click()
  await nav.getByRole('link', { name: '排班', exact: true }).click()
  const row = page.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SHIFT_REPORT_E+'"]')
  await expect(row).toBeVisible()
  const report = row.getByRole('button', { name: '班次经营日报' })
  if (await report.isVisible()) {
    await report.click()
  } else {
    await row.getByRole('button', { name: /更多操作|操作/ }).click()
    await page.getByRole('menuitem', { name: '班次经营日报' }).click()
  }
  await expect(page.getByRole('heading', { name: '2026-11-11' })).toBeVisible()
  const regions = ['A 班','B 班','C 班','D 班','E 班','全天合计']
  const ratios = ['5.00','0.00','不可计算','2.00','123.46','30.32']
  for (const [index, name] of regions.entries()) {
    const value = page.getByRole('region', { name, exact: true }).getByText('ROI', { exact: true }).locator('+ dd')
    await expect(value).toHaveText(ratios[index])
  }
  await page.setViewportSize({ width: 390, height: 820 })
  const body = page.locator('.ant-drawer-body:visible')
  await expect(body.getByRole('heading', { name: 'E 班' })).toBeVisible()
  expect(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy()
})
