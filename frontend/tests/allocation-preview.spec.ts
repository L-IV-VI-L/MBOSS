/** 用同一财务账号逐笔办理，核对提交前预览、跨月冲回和历史余额。 */
import { expect, test } from '@playwright/test'

test('财务预览核销后逐笔对余额，跨月冲回仍可查上月余额', async ({page}) => {
  test.setTimeout(90000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_allocation_finance')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ALLOCATION_FINANCE_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  await page.goto('/finance/receivables')
  const asOf = page.getByLabel('截至日期（留空取今天）')
  await asOf.fill('2026-10-31')
  const row = page.getByRole('row').filter({hasText:'FIN06-AR'})
  const form = page.getByRole('dialog')
  const amount = form.locator('#business-amount')
  const submit = form.getByRole('button',{name:'提交',exact:true})
  const preview = form.getByRole('region',{name:'核销预览'})
  async function fillAllocation(receipt:string, date:string, value:string) {
    const candidates = page.waitForResponse(r => {
      const url = new URL(r.url())
      return url.pathname==='/api/finance/receipts/' && url.searchParams.get('current')==='1'
    })
    await row.getByRole('button',{name:'核销',exact:true}).click()
    expect((await candidates).status()).toBe(200)
    await form.getByLabel('到账凭证',{exact:true}).click()
    const option = form.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:receipt})
    // 九月有两个已确认版本，只能选到最新一条；预览金额随它读取。
    await expect(option).toHaveCount(1)
    await option.click()
    await form.locator('#business-effective_on').fill(date)
    await amount.fill(value)
  }
  async function checkPreview(available:string, used:string, remaining:string) {
    await expect(preview.locator('dd')).toHaveText([available,used,remaining])
    await expect(submit).toBeEnabled()
  }
  async function commitAndCheck(remaining:string) {
    await submit.click()
    await expect(form).toBeHidden()
    await expect(row.getByRole('cell',{name:remaining,exact:true})).toBeVisible()
  }

  await fillAllocation('FIN06-CASH-9','2026-09-02','50001')
  await expect(preview.getByRole('alert')).toContainText('超过可核销上限')
  await expect(preview.locator('dd')).toHaveText(['50000.00','50001.00','50000.00'])
  await expect(preview.getByText('预计剩余应收')).toHaveCount(0)
  await expect(submit).toBeDisabled()
  await page.setViewportSize({width:390,height:844})
  await expect(preview.getByText('本次可核销上限')).toBeInViewport()
  await amount.fill('50000')
  await checkPreview('50000.00','50000.00','50000.00')
  await expect(preview.getByRole('alert')).toHaveCount(0)
  await expect(preview.getByText('预计剩余应收')).toBeInViewport()
  await expect(submit).toBeInViewport()
  await page.setViewportSize({width:1440,height:1000})
  await commitAndCheck('50000.00')

  await fillAllocation('FIN06-CASH-10','2026-10-02','18000')
  await checkPreview('20000.00','18000.00','32000.00')
  await amount.fill('20000')
  await checkPreview('20000.00','20000.00','30000.00')
  await commitAndCheck('30000.00')

  // 从获授权的应收详情取第二次实际核销流水编号，再在原单上冲回部分金额。
  const detailResponse = page.waitForResponse(r => /\/api\/finance\/receivables\/\d+\/\?as_of=/.test(r.url()))
  await row.getByRole('button',{name:'查看详情',exact:true}).click()
  const detail = await (await detailResponse).json() as {movements:{effective_on:string; id:number}[]}
  expect(detail.movements).toHaveLength(2)
  const original = detail.movements.find(move=>move.effective_on==='2026-10-02')
  expect(original).toBeDefined()
  await page.keyboard.press('Escape')
  await row.getByRole('button',{name:'冲回',exact:true}).click()
  await form.locator('#business-allocation_id').fill(String(original!.id))
  await form.locator('#business-effective_on').fill('2026-10-05')
  await amount.fill('10000')
  await commitAndCheck('40000.00')

  await fillAllocation('FIN06-CASH-10','2026-10-06','10000')
  await checkPreview('10000.00','10000.00','30000.00')
  await form.getByRole('button',{name:'取消',exact:true}).click()
  await expect(row.getByRole('cell',{name:'40000.00',exact:true})).toBeVisible()
  await asOf.fill('2026-09-30')
  await expect(row.getByRole('cell',{name:'50000.00',exact:true})).toBeVisible()
})
