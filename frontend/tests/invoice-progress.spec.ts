/** 普通财务从月收入查原票，冲红重开后按该结算的剩余应开补齐票面。 */
import {expect, test, type Locator, type Page} from '@playwright/test'

async function action(page:Page, row:Locator, name:string) {
  await expect(row).toBeVisible()
  const direct=row.getByRole('button',{name,exact:true}), more=row.getByRole('button',{name:/^(更多)?操作$/})
  await expect(direct.or(more).first()).toBeVisible()
  if (await direct.count()) await direct.click()
  else {
    await more.click()
    await page.getByRole('menuitem',{name,exact:true}).click()
  }
}

test('从组合查询办理跨月冲红、重开和分次补开并回查千川原单',async({page,browser},info)=>{
  test.setTimeout(180000)
  const code=process.env.MBOSS_E2E_INVOICE_PROGRESS_CODE!, month='2026-10'
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  const origin=code+'-FIRST', red=code+'-RED', reissued=code+'-NEW', last=code+'-REST'
  const exactRow=(p:Page, no:string)=>p.getByRole('row').filter({has:p.getByRole('cell',{name:no,exact:true})})
  async function submit(dialog:Locator){
    await dialog.getByRole('button',{name:'提交',exact:true}).click()
    await expect(dialog).toBeHidden()
  }
  async function invoiceAction(p:Page, no:string, label:string){
    await action(p,exactRow(p,no),label)
    return p.getByRole('dialog',{name:label,exact:true})
  }
  async function progress(p:Page, stage:string, left:string){
    await p.goto('/finance/project-income')
    await p.getByLabel('所属月份',{exact:true}).fill(month)
    const filter=p.getByRole('form',{name:'项目收入筛选'})
    await filter.getByLabel('项目名称').fill(code)
    await filter.getByLabel('收入确认状态').selectOption({label:'已确认'})
    await filter.getByLabel('回款状态').selectOption({label:'无已确认关联应收'})
    await filter.getByLabel('开票状态').selectOption({label:stage})
    const loaded=p.waitForResponse(r=>r.url().includes('/api/finance/project-income/?') && r.url().includes('invoice_status='))
    await filter.getByRole('button',{name:'查询',exact:true}).click()
    expect((await loaded).ok()).toBeTruthy()
    const row=exactRow(p,code)
    await expect(row).toContainText(stage)
    const column=await p.getByRole('columnheader',{name:'剩余应开',exact:true}).evaluate(el=>(el as HTMLTableCellElement).cellIndex)
    await expect(row.getByRole('cell').nth(column)).toHaveText(left)
    return row
  }
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill(process.env.MBOSS_E2E_INVOICE_PROGRESS_USER!)
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_INVOICE_PROGRESS_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  const row=await progress(page,'部分开票','400.00')
  await action(page,row,'查看依据')
  const drawer=page.locator('.ant-drawer-content:visible')
  await drawer.getByRole('row').filter({hasText:origin}).getByRole('button',{name:'查看原单'}).click()
  await expect(drawer).toContainText('600.00')
  await expect(drawer).toContainText(origin)
  const mobile=await browser.newContext({baseURL:info.project.use.baseURL,viewport:{width:390,height:844},
    hasTouch:true,isMobile:true,storageState:await page.context().storageState()})
  try{
    const phone=await mobile.newPage()
    for (const [from,label,number,stage,left] of [[origin,'另办冲红',red,'全冲待重开','1,000.00'],
      [red,'凭红票重开',reissued,'部分开票','400.00']]){
      await phone.goto('/finance/invoices')
      const form=await invoiceAction(phone,from,label)
      for(const [field,value] of Object.entries({business_period_month:today.slice(0,7),settlement_period_month:today.slice(0,7),
        issued_on:today,invoice_no:number,gross_amount:'600.00',exception_voucher:number+'-凭据'}))
        await form.locator('#business-'+field).fill(value)
      await submit(form)
      await submit(await invoiceAction(phone,number,'确认开票'))
      await progress(phone,stage,left)
    }
    await phone.goto('/finance/income')
    await action(phone,exactRow(phone,code+'-SET'),'按结算开票')
    const form=phone.getByRole('dialog',{name:'登记开票'})
    await expect(form.locator('#business-gross_amount')).toHaveValue('400.00')
    await expect(form).toContainText('该结算剩余应开')
    const basis=form.getByRole('region',{name:'业务月项目依据'})
    await basis.getByRole('button',{name:'查看业务月项目依据'}).click()
    await expect(basis.getByText('已确认千川费用（元）',{exact:true}).locator('+ dd')).toHaveText('38.25')
    const ad=basis.getByRole('listitem').filter({hasText:code+'-AD'})
    await ad.getByRole('button',{name:'查看原单'}).click()
    await expect(ad).toContainText('合成千川充值原单')
    await expect(basis.getByText('关联结算有效开票净额（元）',{exact:true}).locator('+ dd')).toHaveText('600.00')
    expect(await basis.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBeTruthy()
    await basis.screenshot({path:info.outputPath('invoice-progress-mobile.png'),animations:'disabled'})
    await basis.getByRole('button',{name:'收起项目依据'}).click()
    for(const [field,value] of Object.entries({settlement_period_month:month,issued_on:today,subject_code:code,
      issuer_name:'合成销方',invoice_type:'电子普票',invoice_no:last,source_record_key:last,initial_adjustment_reason:'分次补齐尾款'}))
      await form.locator('#business-'+field).fill(value)
    await submit(form)
    await submit(await invoiceAction(phone,last,'确认开票'))
    await progress(phone,'补开完成','0.00')
    const filter=phone.getByRole('form',{name:'项目收入筛选'})
    await filter.getByLabel('开票状态').selectOption({label:'全冲待重开'})
    const filtered=phone.waitForResponse(r=>r.url().includes('invoice_status=credited'))
    await filter.getByRole('button',{name:'查询',exact:true}).click()
    expect((await filtered).ok()).toBeTruthy()
    await expect(exactRow(phone,code)).toHaveCount(0)
  }finally{await mobile.close()}
})
