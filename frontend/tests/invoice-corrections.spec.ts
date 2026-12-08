/** 通过正式工作台将超期票据冲红后重开，逐次确认独立票据。 */
import {expect, test, type Page} from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function choose(page: Page, number: string, label: string) {
  const row = page.getByRole('row').filter({has:page.getByRole('cell',{name:number, exact:true})})
  const direct = row.getByRole('button',{name:label, exact:true})
  await expect(row).toBeVisible()
  if (await direct.count()) await direct.click()
  else {
    await row.getByRole('button',{name:/^(更多)?操作$/}).click()
    await page.getByRole('menuitem',{name:label, exact:true}).click()
  }
  return page.getByRole('dialog',{name:label})
}

test('超期原票按凭据冲红及重开，实际票面和历史原票分别可查', async ({page}) => {
  test.setTimeout(90_000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录', exact:true}).click()
  const mainNav = page.getByRole('navigation',{name:'主导航'})
  const finance = mainNav.getByRole('button',{name:'财务管理', exact:true})
  if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
  await openWorkflowEntry(mainNav, '开票台账')
  const today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  for (const [source, label, number] of [
    ['EDGE-ORIGINAL-30','另办冲红','EDGE-CREDIT-30'], ['EDGE-CREDIT-30','凭红票重开','EDGE-REISSUE-30'],
    ['EDGE-VOIDABLE-30','凭作废证明全额换开','EDGE-REPLACE-30'],
  ]) {
    const form = await choose(page, source, label)
    for (const [key, value] of Object.entries({business_period_month:today.slice(0,7),settlement_period_month:today.slice(0,7),
      issued_on:today, invoice_no:number, gross_amount:'106.00', exception_voucher:number+'-凭证'})) {
      await form.locator('#business-'+key).fill(value)
    }
    if (label === '凭作废证明全额换开') await form.locator('#business-cancellation_on').fill(today)
    await form.getByRole('button',{name:'提交'}).click()
    await expect(form).toBeHidden()
    const confirm = await choose(page, number, '确认开票')
    await confirm.getByRole('button',{name:'提交'}).click()
    await expect(confirm).toBeHidden()
  }
  for (const number of ['EDGE-ORIGINAL-30','EDGE-CREDIT-30','EDGE-REISSUE-30','EDGE-VOIDABLE-30','EDGE-REPLACE-30']) {
    await expect(page.getByRole('row').filter({hasText:number})).toContainText('已确认')
  }
})
