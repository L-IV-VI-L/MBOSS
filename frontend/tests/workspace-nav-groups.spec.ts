/** 普通财务在桌面、图标侧栏和窄屏抽屉中展开业务分组并进入获准台账。 */
import { expect, test, type Page } from '@playwright/test'

async function loginFinance(page: Page) {
  await page.goto('/login')
  await page.getByLabel('登录名', {exact: true}).fill(process.env.MBOSS_E2E_ANALYTICS_USER!)
  await page.getByLabel('密码', {exact: true}).fill(process.env.MBOSS_E2E_ANALYTICS_PASSWORD!)
  await page.getByRole('button', {name: '登录', exact: true}).click()
  await expect(page.getByRole('heading', {name: '我的系统'})).toBeVisible()
}

function financeNavigation(page: Page) {
  const nav = page.getByRole('navigation', {name: '主导航'})
  const button = (name: string) => nav.getByRole('button', {name, exact: true})
  const link = (name: string) => nav.getByRole('link', {name, exact: true})
  return {
    nav, finance: button('财务管理'), settlement: button('结算与开票'), collections: button('应收与回款'),
    income: link('结算收入台账'), invoice: link('开票台账'), receivable: link('正式应收'), receipt: link('回款记录'),
  }
}

test('财务侧栏分组可独立收放，直达台账时展开所属分组', async ({page}, info) => {
  await loginFinance(page)
  const menu = financeNavigation(page)
  await menu.finance.click()
  await expect(menu.settlement).toHaveAttribute('aria-expanded', 'false')
  await expect(menu.collections).toHaveAttribute('aria-expanded', 'false')
  await expect(menu.invoice).toBeHidden()
  await expect(menu.receivable).toBeHidden()
  await expect(menu.nav.getByRole('button', {name: '费用与报销'})).toHaveCount(0)

  await menu.settlement.press('Enter')
  await expect(menu.income).toBeVisible()
  await expect(menu.invoice).toBeVisible()
  await expect(menu.collections).toHaveAttribute('aria-expanded', 'false')
  await page.getByRole('heading', {name: '我的系统'}).click()
  await menu.nav.locator('.nav-group').filter({has: page.getByRole('button', {name: '结算与开票'})})
    .screenshot({path: info.outputPath('finance-sidebar-groups.png'), animations: 'disabled'})
  await menu.collections.press('Space')
  await expect(menu.settlement).toHaveAttribute('aria-expanded', 'true')
  await expect(menu.receivable).toBeVisible()
  await menu.settlement.click()
  await expect(menu.invoice).toBeHidden()
  await expect(menu.receipt).toBeVisible()
  await menu.receipt.click()
  await expect(page).toHaveURL(/\/finance\/receipts$/)

  // 直接进入另一组的业务链接，绕过任何菜单点击以验证路由定位。
  await page.goto('/finance/invoices')
  await expect(menu.finance).toHaveAttribute('aria-expanded', 'true')
  await expect(menu.settlement).toHaveAttribute('aria-expanded', 'true')
  await expect(menu.invoice).toHaveAttribute('aria-current', 'page')
})

test('图标侧栏在浮层中展开财务分组，Escape 返回系统按钮', async ({page}) => {
  await loginFinance(page)
  await page.getByRole('button', {name: '收起侧栏', exact: true}).click()
  const menu = financeNavigation(page)
  await menu.finance.press('Enter')
  await expect(menu.collections).toHaveAttribute('aria-expanded', 'false')
  await menu.collections.press('Enter')
  await expect(menu.receipt).toBeVisible()
  await menu.collections.press('Escape')
  await expect(menu.finance).toBeFocused()
  await expect(menu.collections).toBeHidden()
  await menu.finance.press('Enter')
  await menu.settlement.click()
  await menu.invoice.click()
  await expect(page).toHaveURL(/\/finance\/invoices$/)
  await expect(menu.finance).toHaveAttribute('aria-expanded', 'false')
})

test('手机抽屉定位当前台账，可展开另一分组并前往应收', async ({page}, info) => {
  await page.setViewportSize({width: 390, height: 844})
  await loginFinance(page)
  await page.goto('/finance/income')
  await page.getByRole('button', {name: '打开导航'}).click()
  const drawer = page.getByRole('dialog', {name: '工作区导航'})
  const menu = financeNavigation(page)
  await expect(menu.income).toHaveAttribute('aria-current', 'page')
  await expect(menu.settlement).toHaveAttribute('aria-expanded', 'true')
  await menu.settlement.click()
  await menu.collections.click()
  await expect(menu.receivable).toBeVisible()
  await expect(menu.invoice).toBeHidden()
  await page.screenshot({path: info.outputPath('finance-mobile-groups.png'), animations: 'disabled'})
  await menu.receivable.click()
  await expect(page).toHaveURL(/\/finance\/receivables$/)
  await expect(drawer).toBeHidden()
  await expect(page.locator('main h1').first()).toHaveText('正式应收')
})
