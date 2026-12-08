/** 普通财务从工作台导航选择月份，再在模拟手机上更正并回查同一张原单。 */
import { expect, test, type Locator, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function enter(page: Page, mobile = false) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env.MBOSS_E2E_COST_USER!)
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_COST_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  if (mobile) await page.getByRole('button',{name:'打开导航'}).click()
  const nav = page.getByRole('navigation',{name:'主导航'})
  await nav.getByRole('button',{name:'财务管理',exact:true}).click()
  await openWorkflowEntry(nav, '财务配置')
  await expect(page.getByRole('heading',{name:'利润提成成本归属'})).toBeVisible()
}

async function verifyHistory(dialog: Locator) {
  const versions = dialog.getByRole('listitem')
  await expect(versions).toHaveCount(2)
  await expect(versions.filter({hasText:'第 2 版'})).toContainText('成本归属月2027-01')
  await expect(versions.filter({hasText:'第 1 版'})).toContainText('成本归属月2026-12')
  for (const version of await versions.all()) {
    await expect(version.locator('dt').filter({hasText:'业绩月'}).locator('..')).toHaveText('业绩月2026-11')
    await expect(version.locator('dt').filter({hasText:'确认月'}).locator('..')).toHaveText(/确认月\d{4}-\d{2}/)
    await expect(version.locator('dt').filter({hasText:'当时实际发薪月'}).locator('..')).toHaveText('当时实际发薪月待发薪')
  }
  await expect(dialog.getByText('财务复核后结转一月',{exact:true})).toBeVisible()
}

async function bookInDecember(page: Page) {
  await page.getByLabel('归属状态').selectOption('PENDING')
  await expect(page.getByText('1000.00',{exact:true}).first()).toBeVisible()
  await page.getByRole('button',{name:'选择月份',exact:true}).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('待发薪',{exact:true})).toBeVisible()
  await expect(dialog.getByLabel('选择成本归属月')).toHaveValue('')
  await dialog.getByLabel('选择成本归属月').fill('2026-12')
  await dialog.getByRole('button',{name:'保存成本归属'}).click()
  await expect(page.getByText(/已归入 2026-12/)).toBeVisible()
  await expect(page.getByText('当前筛选下没有提成原单')).toBeVisible()
}

async function moveToJanuary(screen: Page) {
  await screen.getByRole('button',{name:'查看归属',exact:true}).tap()
  const sheet = screen.getByRole('dialog')
  await expect(sheet.getByLabel('选择成本归属月')).toHaveValue('2026-12')
  await sheet.getByLabel('选择成本归属月').fill('2027-01')
  await sheet.getByLabel('更正原因').fill('财务复核后结转一月')
  await sheet.getByRole('button',{name:'保存成本归属'}).tap()
  await expect(screen.getByText(/已归入 2027-01/)).toBeVisible()
}

test('财务从首页逐笔选月，手机更正后保留原单和两个归属版本', async ({page,browser,baseURL}) => {
  test.setTimeout(100000)
  await enter(page)
  const previouslyBooked = process.env.MBOSS_E2E_COST_EXISTING === '1'
  if (previouslyBooked) {
    // 持久验收复用原单，分别在电脑和触屏查看已经办过的两版归属。
    await page.getByLabel('成本归属月',{exact:true}).fill('2027-01')
    await page.getByRole('button',{name:'查看归属',exact:true}).click()
    await verifyHistory(page.getByRole('dialog'))
  } else {
    await bookInDecember(page)
  }

  const phone = await browser.newContext({baseURL, viewport:{width:390,height:844},isMobile:true,hasTouch:true,deviceScaleFactor:2})
  try {
    const screen = await phone.newPage()
    await enter(screen,true)
    if (!previouslyBooked) await moveToJanuary(screen)
    await screen.reload()
    await screen.getByLabel('成本归属月',{exact:true}).fill('2026-12')
    await expect(screen.getByText('当前筛选下没有提成原单')).toBeVisible()
    await screen.getByLabel('成本归属月',{exact:true}).fill('2027-01')
    await screen.getByRole('button',{name:'查看归属',exact:true}).tap()
    await verifyHistory(screen.getByRole('dialog'))
    expect(await screen.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  } finally { await phone.close() }
})
