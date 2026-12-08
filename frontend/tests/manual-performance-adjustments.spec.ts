/** 实际按登记人、审批人两个会话核对历史绩效追补。 */
import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function login(page:Page, name:string, password:string, menu='手工绩效调整') {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(name)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'人力资源',exact:true}).click()
  await openWorkflowEntry(page.getByRole('navigation', {name:'主导航'}), menu)
}

async function query(page:Page, button='查询') {
  const loaded=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/hr/performance-adjustments/' &&
    response.request().method()==='GET' && response.status()===200)
  await page.getByRole('form',{name:'绩效调整筛选'}).getByRole('button',{name:button,exact:true}).click()
  await loaded
}

test('HR 登记绩效调整，次月工资采用补发并查回审核依据',async({page,browser}, info)=>{
  test.setTimeout(150000)
  await login(page,'manual_submitter',process.env.MBOSS_E2E_MANUAL_SUBMIT!)
  const filters=page.getByRole('form',{name:'绩效调整筛选'})
  await filters.getByLabel('绩效归属月').fill('2026-10')
  await query(page)
  await page.getByRole('button',{name:'登记绩效调整'}).click()
  const form=page.getByRole('dialog')
  await expect(form.getByLabel('绩效归属月')).toHaveValue('2026-10')
  await form.getByLabel('绩效归属月').fill('2026-11')
  await form.locator('#business-result_id').click()
  await page.locator('.ant-select-item-option:visible').filter({hasText:'调整复核样例'}).click()
  await form.getByLabel('增减金额（元）').fill('200')
  await form.getByLabel('调整原因').fill('复核总经理 11 月绩效')
  await form.getByRole('button',{name:'提交'}).click()
  await expect(form).toBeHidden()
  const draft=page.getByRole('row').filter({hasText:'复核总经理 11 月绩效'})
  await filters.getByLabel('绩效归属月').fill('2026-11')
  await filters.getByLabel('审批状态').selectOption('DRAFT')
  await query(page)
  await expect(draft).toContainText('200.00')
  await expect(draft.getByRole('button',{name:'确认调整'})).toHaveCount(0)
  await filters.getByLabel('发放月',{exact:true}).fill('2026-11')
  await query(page)
  await expect(draft).toHaveCount(0)
  const context=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const reviewer=await context.newPage()
    await login(reviewer,'manual_reviewer',process.env.MBOSS_E2E_MANUAL_REVIEW!)
    const reviewFilters=reviewer.getByRole('form',{name:'绩效调整筛选'})
    await reviewFilters.getByLabel('审批状态').selectOption('DRAFT')
    await reviewFilters.getByLabel('员工姓名').fill('复核')
    await query(reviewer)
    const row=reviewer.getByRole('row').filter({hasText:'复核总经理 11 月绩效'})
    await row.getByRole('button',{name:'确认调整'}).click()
    const dialog=reviewer.getByRole('dialog')
    await expect(dialog).toContainText('300.00')
    await dialog.getByRole('button',{name:'提交'}).click()
    await expect(dialog).toBeHidden()
    await expect(row).toHaveCount(0)
    await reviewer.setViewportSize({width:390,height:844})
    await reviewFilters.getByLabel('绩效归属月').fill('2026-11')
    await reviewFilters.getByLabel('发放月',{exact:true}).fill('2026-12')
    await reviewFilters.getByLabel('审批状态').selectOption('CONFIRMED')
    await query(reviewer)
    await expect(row).toContainText('2026-11')
    await expect(row).toContainText('2026-12')
    await expect(row).toContainText('manual_reviewer')
    await expect(row.getByRole('button',{name:'确认调整'})).toHaveCount(0)
    expect(await reviewFilters.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
    await reviewFilters.screenshot({path:info.outputPath('调整查询-手机.png'),animations:'disabled'})
    await reviewFilters.getByLabel('发放月',{exact:true}).fill('2026-11')
    await query(reviewer)
    await expect(row).toHaveCount(0)
    await query(reviewer,'清除筛选')
    await expect(row).toContainText('复核总经理 11 月绩效')
  } finally {await context.close()}
  // HR 核对实发工资时，实际采用的原单仍属于 11 月。财务另用自己的会话回填个税。
  const pay=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  const finance=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const hr=await pay.newPage(), tax=await finance.newPage()
    await login(hr,'manual_pay',process.env.MBOSS_E2E_MANUAL_PAY!,'工资核算')
    const dialog=hr.getByRole('dialog')
    async function submit(active:Page) {
      const form=active.getByRole('dialog')
      await form.getByRole('button',{name:'提交',exact:true}).click()
      await expect(form).toBeHidden()
    }
    await hr.getByRole('button',{name:'试算工资',exact:true}).click()
    await dialog.getByLabel('工资所属月',{exact:true}).fill('2026-12')
    await dialog.getByLabel('计薪任职',{exact:true}).fill('PERF-A1')
    await dialog.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'PERF-A1'}).click()
    await submit(hr)
    const run=(active:Page)=>active.getByRole('row').filter({hasText:'调整复核样例'}).filter({hasText:'2200.00'})
    await run(hr).getByRole('button',{name:'确认应发',exact:true}).click()
    await submit(hr)
    await login(tax,'manual_tax',process.env.MBOSS_E2E_MANUAL_TAX!,'工资核算')
    await run(tax).getByRole('button',{name:'回填个税',exact:true}).click()
    await tax.locator('#business-tax_amount').fill('0')
    await tax.locator('#business-source_record_key').fill('绩效补发税额反馈')
    await submit(tax)
    await hr.reload()
    await run(hr).getByRole('button',{name:'确认实发',exact:true}).click()
    await submit(hr)
    await openWorkflowEntry(hr.getByRole('navigation', {name:'主导航'}), '工资结果')
    await hr.getByRole('row').filter({hasText:'调整复核样例'}).getByRole('button',{name:'明细与来源',exact:true}).click()
    const source=hr.getByRole('region',{name:'手工绩效调整依据'})
    await source.locator('summary').click()
    for(const [label,value] of [['绩效归属月','2026-11'],['发放月','2026-12'],['原绩效金额（元）','300.00'],
      ['增减金额（元）','200.00'],['确认人','manual_reviewer'],['调整原因','复核总经理 11 月绩效']]) {
      await expect(source.getByText(label,{exact:true}).locator('+ dd')).toHaveText(value)
    }
    await hr.setViewportSize({width:390,height:844})
    await source.scrollIntoViewIfNeeded()
    expect(await source.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
    await source.screenshot({path:info.outputPath('绩效补发依据-手机.png'),animations:'disabled'})
  } finally {await finance.close();await pay.close()}
})
