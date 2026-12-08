import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function login(page:Page, account:string, password:string, mobile=false) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(account)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  if(mobile) await page.getByRole('button',{name:'打开导航'}).tap()
  await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'财务管理',exact:true}).click()
  await openWorkflowEntry(page.getByRole('navigation', {name:'主导航'}), '经营费用补录')
}

async function chooseExpenseField(page:Page, field:string, name:string) {
  const form=page.getByRole('dialog')
  const input=page.locator('#business-'+field)
  await form.locator('.ant-select-selector').filter({has:input}).click()
  if(field==='expense_subject') await input.fill(name)
  await page.locator('.ant-select-item-option:visible').filter({hasText:name}).first().click()
}

test('经办按房号均摊租金，财务在模拟手机确认并回查更正前的原单',async({page,browser,baseURL})=>{
  test.setTimeout(120000)
  const voucher=process.env.MBOSS_E2E_RENT_VOUCHER ?? 'TEST-RENT-ROOMS'
  const projectA=process.env.MBOSS_E2E_RENT_A ?? '千川验收项目'
  const projectB=process.env.MBOSS_E2E_RENT_B ?? '房租验收项目'
  await login(page,process.env.MBOSS_E2E_RENT_ENTRY ?? 'manual_exp_entry',process.env.MBOSS_E2E_MANUAL_EXP_ENTRY!)
  await page.getByRole('button',{name:'登记费用原单'}).click()
  const form=page.getByRole('dialog')
  await form.getByLabel('凭据主体').fill('房租功能验收')
  await form.getByLabel('凭据号',{exact:true}).fill(voucher)
  await form.getByLabel('凭据行号').fill('1')
  await form.getByLabel('费用所属月').fill('2026-11')
  await form.getByLabel('金额（元）',{exact:true}).fill('12000')
  await chooseExpenseField(page,'bearer_code','房租按房号分摊')
  await form.getByRole('button',{name:'添加房号'}).click()
  await form.getByRole('button',{name:'添加房号'}).click()
  for (const [index,project] of [projectA,projectA,projectB].entries()) {
    const row=form.getByRole('group',{name:'第 '+(index+1)+' 间房'})
    await row.getByLabel('房号',{exact:true}).fill(String(201+index))
    const select=row.getByLabel('承担项目')
    const choice=select.getByRole('option').filter({hasText:project})
    await expect(choice).toHaveCount(1)
    await select.selectOption((await choice.getAttribute('value'))!)
  }
  await expect(form.getByLabel('按承担方合计')).toContainText('8000.00 元')
  await form.getByLabel('费用说明及依据').fill('按租用的 201 至 203 房登记')
  async function save(p:Page) {
    const dialog=p.getByRole('dialog')
    await dialog.getByRole('button',{name:'提交',exact:true}).click()
    await expect(dialog).toBeHidden()
  }
  await save(page)
  const bill=(p:Page,month:string)=>p.getByRole('row').filter({hasText:voucher}).filter({hasText:month})
  const phone=await browser.newContext({baseURL,viewport:{width:390,height:844},isMobile:true,hasTouch:true,deviceScaleFactor:2})
  try {
    const review=await phone.newPage()
    await login(review,process.env.MBOSS_E2E_RENT_REVIEW ?? 'manual_exp_review',process.env.MBOSS_E2E_MANUAL_EXP_REVIEW!,true)
    async function openRow(month:string,action:string) {
      const row=bill(review,month)
      const direct=row.getByRole('button',{name:action,exact:true})
      await expect(row).toBeVisible()
      if (await direct.count()) await direct.tap()
      else {
        await row.getByRole('button',{name:'操作',exact:true}).tap()
        await review.getByRole('menuitem',{name:action,exact:true}).tap()
      }
    }
    await openRow('2026-11','确认费用原单')
    const check=review.getByRole('dialog')
    await expect(check.getByLabel('按承担方合计')).toContainText(projectA+'8000.00 元')
    await expect(check.getByLabel('按承担方合计')).toContainText(projectB+'4000.00 元')
    await save(review)
    await page.reload()
    await bill(page,'2026-11').getByRole('button',{name:'更正费用原单'}).click()
    await expect(form.getByRole('group')).toHaveCount(3)
    await form.getByLabel('费用所属月').fill('2026-12')
    await form.getByLabel('金额（元）').fill('100.01')
    await form.getByRole('group',{name:'第 2 间房'}).getByLabel('承担项目').selectOption('VACANT')
    await form.getByRole('group',{name:'第 3 间房'}).getByLabel('承担项目').selectOption('PENDING')
    await form.getByLabel('更正原因').fill('按十二月租金单更正房间用途')
    await save(page)
    await review.reload()
    await openRow('2026-12','确认费用原单')
    await expect(check.getByLabel('按承担方合计')).toContainText('项目待确认33.33 元')
    await save(review)
    await openRow('2026-11','查看详情')
    const detail=review.locator('.ant-drawer-content:visible')
    await expect(detail.getByLabel('房号分摊明细')).toContainText(projectA)
    await expect(detail.getByLabel('按承担方合计')).toContainText('8000.00 元')
    await expect(detail).toContainText('已有后续版本')
    expect(await detail.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
  } finally {await phone.close()}
})

test('财务按部门登记手续费，确认后跨月更正并回查旧凭据行',async({page,browser},info)=>{
  test.setTimeout(120000)
  await login(page,'manual_exp_entry',process.env.MBOSS_E2E_MANUAL_EXP_ENTRY!)
  await page.getByRole('button',{name:'登记费用原单'}).click()
  const form=page.getByRole('dialog')
  async function select(field:string, name:string) {
    await chooseExpenseField(page,field,name)
  }
  async function save(target:Page) {
    const dialog=target.getByRole('dialog')
    await dialog.getByRole('button',{name:'提交',exact:true}).click()
    await expect(dialog).toBeHidden()
  }
  await form.getByLabel('凭据主体').fill('示例业务主体')
  await form.getByLabel('凭据号',{exact:true}).fill('TEST-BANK-11')
  await form.getByLabel('凭据行号').fill('2')
  await form.getByLabel('费用所属月').fill('2026-11')
  await select('expense_subject','手续费')
  await form.getByLabel('金额（元）',{exact:true}).fill('120.35')
  await select('bearer_code','部门承担')
  await select('department_id','经营费用验收部')
  await form.getByLabel('费用说明及依据').fill('按银行回单第 2 行登记')
  await save(page)
  const voucher=(target:Page, amount:string)=>target.getByRole('row').filter({hasText:'TEST-BANK-11'}).filter({hasText:amount})
  await expect(voucher(page,'120.35')).toContainText('经营费用验收部')
  await expect(voucher(page,'120.35').getByRole('button',{name:'确认费用原单'})).toHaveCount(0)
  const context=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const reviewer=await context.newPage()
    await login(reviewer,'manual_exp_review',process.env.MBOSS_E2E_MANUAL_EXP_REVIEW!)
    async function confirm(amount:string) {
      await voucher(reviewer,amount).getByRole('button',{name:'确认费用原单',exact:true}).click()
      const preview=reviewer.getByRole('dialog').locator('dl[aria-label="待确认费用"]')
      await expect(preview).toContainText(amount)
      await expect(preview).toContainText('手续费')
      await save(reviewer)
    }
    await confirm('120.35')
    await page.reload()
    await voucher(page,'120.35').getByRole('button',{name:'更正费用原单'}).click()
    await expect(form.getByLabel('金额（元）')).toHaveValue('120.35')
    await form.getByLabel('费用所属月').fill('2026-12')
    await form.getByLabel('金额（元）').fill('129.08')
    await form.getByLabel('更正原因').fill('按银行更正回单核对月份和金额')
    await save(page)
    await expect(voucher(page,'120.35')).toContainText('已确认')
    await reviewer.reload()
    await confirm('129.08')
    await reviewer.getByLabel('所属月份').fill('2026-11')
    await expect(voucher(reviewer,'120.35')).toContainText('已有后续版本')
    await expect(voucher(reviewer,'129.08')).toHaveCount(0)
    await reviewer.getByLabel('所属月份').fill('2026-12')
    await reviewer.setViewportSize({width:390,height:844})
    await voucher(reviewer,'129.08').getByRole('button',{name:'查看详情'}).click()
    const detail=reviewer.locator('.ant-drawer-content:visible')
    await expect(detail).toContainText('按银行更正回单核对月份和金额')
    await expect(detail).toContainText('TEST-BANK-11')
    await expect(detail.locator('dt').filter({hasText:'承担部门'})).toHaveCount(1)
    await expect(detail).toContainText(/经营费用验收部 · #\d+/)
    await expect(detail.getByText('承担项目',{exact:true})).toHaveCount(0)
    await expect(reviewer.locator('.ant-message-notice')).toHaveCount(0)
    await detail.screenshot({path:info.outputPath('费用原单手机.png'),animations:'disabled'})
  } finally {await context.close()}
})

test('财务选项目登记千川支出，凭同一原单改归公司后查回两个版本', async ({page,browser})=>{
  await login(page,'manual_exp_entry',process.env.MBOSS_E2E_MANUAL_EXP_ENTRY!)
  await page.getByRole('button',{name:'登记费用原单'}).click()
  const form=page.getByRole('dialog')
  const voucher='TEST-12-DOUYIN'
  async function choose(key:string,name:string) {
    await chooseExpenseField(page,key,name)
  }
  const submit=async(target:Page)=>{
    const dialog=target.getByRole('dialog')
    await dialog.getByRole('button',{name:'提交',exact:true}).click()
    await expect(dialog).toBeHidden()
  }
  const row=(target:Page)=>target.getByRole('row').filter({hasText:voucher})
  await expect(form.getByText('未选项目，此笔归入公司直接支出。请注明支出原因。')).toBeVisible()
  await form.getByLabel('凭据主体').fill('费用归属验收')
  await form.getByLabel('凭据号',{exact:true}).fill(voucher)
  await form.getByLabel('凭据行号').fill('1')
  await form.getByLabel('费用所属月').fill('2026-11')
  await choose('expense_subject','千川投流')
  await form.getByLabel('金额（元）',{exact:true}).fill('600.50')
  await choose('project_id','千川验收项目')
  await expect(form.locator('.ant-select-selector').filter({hasText:'项目承担'})).toBeVisible()
  await form.getByLabel('费用说明及依据').fill('千川十一月已消耗金额')
  await submit(page)
  const context=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const review=await context.newPage()
    await login(review,'manual_exp_review',process.env.MBOSS_E2E_MANUAL_EXP_REVIEW!)
    await row(review).getByRole('button',{name:'确认费用原单'}).click()
    await expect(review.getByRole('dialog')).toContainText('千川验收项目')
    await submit(review)
    await page.reload()
    await row(page).getByRole('button',{name:'更正费用原单'}).click()
    await choose('bearer_code','公司承担')
    await form.getByLabel('费用说明及依据').fill('')
    await form.getByLabel('更正原因').fill('核对付款人后调整承担方')
    await form.getByRole('button',{name:'提交',exact:true}).click()
    await expect(form.getByRole('alert')).toContainText('请填写支出原因')
    await form.getByLabel('费用说明及依据').fill('该场为公司统一推广')
    await submit(page)
    await review.reload()
    const company=row(review).filter({hasText:'公司承担'})
    await company.getByRole('button',{name:'确认费用原单'}).click()
    await submit(review)
    await review.setViewportSize({width:390,height:844})
    await review.getByLabel('凭据号',{exact:true}).fill(voucher)
    await review.getByLabel('凭据号',{exact:true}).press('Enter')
    await expect(row(review)).toHaveCount(2)
    await expect(company).toContainText('已确认')
    await expect(row(review).filter({hasText:'项目承担'})).toContainText('已有后续版本')
  } finally {await context.close()}
})
