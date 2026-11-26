/** 实际按登记人、审批人两个会话核对历史绩效追补。 */
import { expect, test, type Page } from '@playwright/test'

async function login(page:Page, name:string, password:string) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(name)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'人力资源',exact:true}).click()
  await page.getByRole('link',{name:'手工绩效调整',exact:true}).click()
}

test('HR 登记已确认月份的绩效调整，另一名审批人确认次月补发',async({page,browser})=>{
  test.setTimeout(90000)
  await login(page,'manual_submitter',process.env.MBOSS_E2E_MANUAL_SUBMIT!)
  await page.getByRole('button',{name:'登记绩效调整'}).click()
  const form=page.getByRole('dialog')
  await form.getByLabel('绩效归属月').fill('2026-11')
  await form.locator('#business-result_id').click()
  await page.locator('.ant-select-item-option:visible').filter({hasText:'调整复核样例'}).click()
  await form.getByLabel('增减金额（元）').fill('200')
  await form.getByLabel('调整原因').fill('复核总经理 11 月绩效')
  await form.getByRole('button',{name:'提交'}).click()
  await expect(form).toBeHidden()
  const draft=page.getByRole('row').filter({hasText:'复核总经理 11 月绩效'})
  await expect(draft).toContainText('200.00')
  await expect(draft.getByRole('button',{name:'确认调整'})).toHaveCount(0)
  const context=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const reviewer=await context.newPage()
    await login(reviewer,'manual_reviewer',process.env.MBOSS_E2E_MANUAL_REVIEW!)
    const row=reviewer.getByRole('row').filter({hasText:'复核总经理 11 月绩效'})
    await row.getByRole('button',{name:'确认调整'}).click()
    const dialog=reviewer.getByRole('dialog')
    await expect(dialog).toContainText('300.00')
    await dialog.getByRole('button',{name:'提交'}).click()
    await expect(dialog).toBeHidden()
    await expect(row).toContainText('2026-11')
    await expect(row).toContainText('2026-12')
    await expect(row).toContainText('manual_reviewer')
    await expect(row.getByRole('button',{name:'确认调整'})).toHaveCount(0)
  } finally {await context.close()}
})
