import { expect, test, type Page, type Locator } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function login(page:Page) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env.MBOSS_E2E_SALES_FINANCE!)
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_SALES_FINANCE_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'登录',exact:true})).toHaveCount(0)
}
async function navigate(page:Page,section:string,name:string,mobile=false) {
  if(mobile) await page.getByRole('button',{name:'打开导航'}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const menu=nav.getByRole('button',{name:section,exact:true})
  if(await menu.getAttribute('aria-expanded')!=='true') await menu.click()
  await openWorkflowEntry(nav, name)
  await expect(page.getByRole('heading',{name,exact:true})).toBeVisible()
}
async function action(page:Page,row:Locator,label:string) {
  await expect(row).toBeVisible()
  const direct=row.getByRole('button',{name:label,exact:true})
  if(await direct.count()) await direct.click()
  else {
    await row.getByRole('button',{name:/^(操作|更多操作)$/}).click()
    await page.getByRole('menuitem',{name:label,exact:true}).click()
  }
}

async function filterVoucher(page:Page, voucher:string) {
  const filtered=page.waitForResponse(r=>new URL(r.url()).searchParams.get('voucher_no')===voucher && r.ok())
  const input=page.getByLabel('凭据号',{exact:true})
  await input.fill(voucher)
  await input.press('Enter')
  await filtered
}

test('财务选择同一笔实付，手机确认后回查项目月结',async({page,browser,baseURL})=>{
  test.setTimeout(110000)
  const code=process.env.MBOSS_E2E_SALES_CODE!
  const bill=code+'-AD', bank=code+'-BANK', reason='按银行回单核实为同一笔推广付款'
  await login(page)
  await navigate(page,'财务管理','经营费用补录')
  await filterVoucher(page,bill)
  const original=page.getByRole('row').filter({hasText:bill})
  await action(page,original,'关联报销实付')
  const form=page.getByRole('dialog',{name:'关联报销实付'})
  await expect(form).toBeVisible()
  const select=form.getByLabel('对应报销实付')
  const choice=select.getByRole('option').filter({hasText:bank})
  await expect(choice).toContainText('报销单 #'+process.env.MBOSS_E2E_MATCH_CLAIM)
  await expect(choice).toContainText('500.00 元')
  await select.selectOption((await choice.getAttribute('value'))!)
  await form.getByLabel('核对说明').fill(reason)
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(form).toBeHidden()

  const phone=await browser.newContext({baseURL,isMobile:true,hasTouch:true,viewport:{width:390,height:844}})
  try {
    const screen=await phone.newPage()
    await login(screen)
    await navigate(screen,'财务管理','经营费用补录',true)
    await filterVoucher(screen,bill)
    const draft=screen.getByRole('row').filter({hasText:bill}).filter({hasText:'草稿'})
    await action(screen,draft,'确认费用原单')
    const confirm=screen.getByRole('dialog')
    await expect(confirm.getByLabel('待确认费用')).toContainText(bank)
    await expect(confirm.getByLabel('待确认费用')).toContainText(reason)
    await confirm.getByRole('button',{name:'提交',exact:true}).click()
    await expect(confirm).toBeHidden()
    await expect(draft).toHaveCount(0)
    await navigate(screen,'项目管理','项目月结核对',true)
    await screen.locator('input[type=month]').fill('2026-11')
    const project=screen.getByRole('row').filter({hasText:'销售费用核对·'+code})
    await expect(project).toBeVisible()
    await expect(project).toContainText('2026-11 经营费用 · 2 笔')
    await action(screen,project,'确认项目月结')
    const closing=screen.getByRole('dialog',{name:'确认项目月结'})
    await expect(closing).toContainText(bank)
    await closing.getByLabel('销售费用处理').selectOption('INCLUDE')
    await closing.getByRole('button',{name:'试算成本和利润'}).click()
    const preview=closing.getByRole('region',{name:'月结试算'})
    for (const [key,amount] of [['销售费用','1000.00'],['总成本','2000.00'],['项目利润','10000.00']]) {
      await expect(preview.getByText(key,{exact:true}).locator('..').locator('dd')).toHaveText(amount+' 元')
    }
    await closing.getByRole('checkbox').check()
    await closing.getByRole('button',{name:'确认月结',exact:true}).click()
    await expect(closing).toBeHidden()
  } finally {await phone.close()}
})

test('财务按主体和生效月配置报表项目，再从手录和报销原单回查',async({page,browser,baseURL})=>{
  test.setTimeout(90000)
  const entity=process.env.MBOSS_E2E_SALES_CODE!
  const expenseGroups: Record<string,string> = {SALES:'销售费用',MANAGEMENT:'管理费用',FINANCIAL:'财务费用'}
  async function look(p:Page,period:string,source:string) {
    const form=p.getByRole('form',{name:'查询原科目归类'})
    await form.getByLabel('凭据主体').fill(entity)
    await form.getByLabel('所属月').fill(period)
    if(source.startsWith('reimbursement:')) {
      await form.getByLabel('原单类型').selectOption('reimbursement')
      const group = expenseGroups[source.split(':')[1]]
      if (!group) throw new Error('测试原单缺少一级科目')
      await form.getByLabel('一级科目').selectOption(group)
    }
    await form.getByLabel('原科目',{exact:true}).selectOption(source)
    await form.getByRole('button',{name:'查询归类'}).click()
    const result=p.getByRole('region',{name:'当月采用的归类'})
    await expect(result).toContainText(period)
    return result
  }
  async function setItem(p:Page,source:string,why:string) {
    const result=await look(p,'2026-11',source)
    await expect(result).toContainText('销售费用 · 其他')
    await result.getByRole('button',{name:'设置当月归类'}).click()
    const edit=result.getByRole('form',{name:'设置报表归类'})
    await edit.getByLabel('报表项目').selectOption('DOUYIN_ADS')
    await edit.getByLabel('设置依据').fill(why)
    await edit.getByRole('button',{name:'保存归类'}).click()
    await expect(result).toContainText('销售费用 · 千川投流')
    await expect(p.getByRole('region',{name:'归类历史'})).toContainText(why)
  }
  await login(page)
  await navigate(page,'财务管理','经营报表科目')
  await expect(await look(page,'2026-11','manual:OTHER')).toContainText('待归类')
  await setItem(page,'manual:SALES_OTHER','按原始推广订单核对手录科目')
  await expect(await look(page,'2026-10','manual:SALES_OTHER')).toContainText('销售费用 · 其他')
  await expect(await look(page,'2026-12','manual:SALES_OTHER')).toContainText('销售费用 · 千川投流')
  await navigate(page,'财务管理','经营费用补录')
  const voucher=entity+'-PROMO'
  await filterVoucher(page,voucher)
  await action(page,page.getByRole('row').filter({hasText:voucher}),'查看详情')
  await expect(page.locator('.ant-drawer-content:visible')).toContainText('销售费用 · 千川投流（配置 #')

  const phone=await browser.newContext({baseURL,isMobile:true,hasTouch:true,viewport:{width:390,height:844}})
  try {
    const screen=await phone.newPage()
    await login(screen)
    await navigate(screen,'财务管理','经营报表科目',true)
    await setItem(screen,'reimbursement:SALES:OTHER','按报销付款依据核对千川支出')
    await expect(await look(screen,'2026-11','reimbursement:FINANCIAL:FINANCIAL_INTEREST')).toContainText('财务费用 · 财务利息')
    await expect(await look(screen,'2026-11','reimbursement:FINANCIAL:BENEFITS')).toContainText('待归类')
    const panel=screen.getByRole('region',{name:'财务经营报表科目'})
    expect(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
    await navigate(screen,'财务管理','费用报销',true)
    await action(screen,screen.getByRole('row').filter({hasText:entity+'-REQ'}),'查看详情')
    const detail=screen.locator('.ant-drawer-content:visible')
    await expect(detail).toContainText(entity+'-BANK')
    await expect(detail).toContainText('销售费用 · 千川投流（配置 #')
    await expect(detail).toContainText('管理费用 · 差旅费用（报表模板）')
    await expect(detail).toContainText('财务费用 · 手续费（报表模板）')
  } finally {await phone.close()}
})

test('财务逐项目核对共享付款，回查两个项目月结和公司承担凭据',async({page,browser,baseURL})=>{
  test.skip(process.env.MBOSS_E2E_SHARED_MATCH!=='1','本次数据仅包含直接项目实付')
  test.setTimeout(120000)
  const code=process.env.MBOSS_E2E_SALES_CODE!
  async function relate(p:Page, part:string, caption:string) {
    const voucher=code+'-SH-'+part
    await filterVoucher(p,voucher)
    const rows=p.getByRole('row').filter({hasText:voucher})
    await action(p,rows,'关联报销实付')
    const form=p.getByRole('dialog',{name:'关联报销实付'})
    const selection=form.getByLabel('对应报销实付')
    const bank=code+'-BANK-'+(part==='C'?'C':'S')
    const option=selection.getByRole('option').filter({hasText:bank})
    await expect(option).toContainText(caption)
    await selection.selectOption((await option.getAttribute('value'))!)
    await form.getByLabel('核对说明').fill('按差旅银行实付和承担方核对')
    await form.getByRole('button',{name:'提交',exact:true}).click()
    await expect(form).toBeHidden()
    const draft=rows.filter({hasText:'草稿'})
    await action(p,draft,'确认费用原单')
    const confirm=p.getByRole('dialog',{name:'确认费用原单'})
    await expect(confirm.getByLabel('待确认费用')).toContainText(caption)
    await confirm.getByRole('button',{name:'提交',exact:true}).click()
    await expect(confirm).toBeHidden()
    await expect(draft).toHaveCount(0)
    await action(p,rows.filter({hasText:'已确认'}),'查看详情')
    const detail=p.locator('.ant-drawer-content:visible')
    await expect(detail).toContainText(caption)
    await detail.getByRole('button',{name:/close|关.*闭/i}).first().click()
    await expect(detail).toBeHidden()
  }
  await login(page)
  await navigate(page,'财务管理','经营费用补录')
  await relate(page,'A','本项目份额 20.00 元')
  const device=await browser.newContext({baseURL,isMobile:true,hasTouch:true,viewport:{width:390,height:844}})
  try {
    const phone=await device.newPage()
    await login(phone)
    await navigate(phone,'财务管理','经营费用补录',true)
    await relate(phone,'B','本项目份额 30.00 元')
    await relate(phone,'C','公司承担')
    await navigate(phone,'项目管理','项目月结核对',true)
    await phone.locator('input[type=month]').fill('2026-12')
    for (const [project,amount,profit] of [['销售费用核对·','20.00','1880.00'],['共享份额乙·','30.00','1870.00']]) {
      const projectRow=phone.getByRole('row').filter({hasText:project+code})
      await action(phone,projectRow,'确认项目月结')
      const close=phone.getByRole('dialog',{name:'确认项目月结'})
      await expect(close).toContainText(code+'-BANK-S')
      await close.getByLabel('销售费用处理').selectOption('INCLUDE')
      await close.getByRole('button',{name:'试算成本和利润'}).click()
      const preview=close.getByRole('region',{name:'月结试算'})
      for(const [field,value] of [['管理费用',amount],['项目利润',profit]]) {
        await expect(preview.getByText(field,{exact:true}).locator('..').locator('dd')).toHaveText(value+' 元')
      }
      await close.getByRole('checkbox').check()
      await close.getByRole('button',{name:'确认月结',exact:true}).click()
      await expect(close).toBeHidden()
    }
  } finally {await device.close()}
})

test('财务从月报科目回查原始凭据，手机核实共享和公司的费用',async({page,browser,baseURL})=>{
  test.skip(process.env.MBOSS_E2E_SHARED_MATCH!=='1','需要共享付款和公司差旅的验收月份')
  test.setTimeout(90000)
  const code=process.env.MBOSS_E2E_SALES_CODE!
  async function find(p:Page,month:string) {
    const lookup=p.getByRole('form',{name:'查询月度费用'})
    await lookup.getByLabel('费用月份').fill(month)
    await lookup.getByLabel('凭据主体').fill(code)
    await lookup.getByRole('button',{name:'查询费用'}).click()
    const summary=p.getByRole('region',{name:'当月费用小计'})
    await expect(summary).toContainText(month)
    return summary
  }
  await login(page)
  await navigate(page,'财务管理','经营费用月报')
  const totals=await find(page,'2026-11')
  await expect(totals).toContainText('1045.00')
  await totals.getByRole('button',{name:/销售费用 · 千川投流.*1000.00/}).click()
  const sources=page.getByRole('region',{name:'费用来源明细'})
  await expect(sources.getByRole('listitem')).toHaveCount(2)
  const independent=sources.getByRole('listitem').filter({hasText:code+'-PROMO'})
  await independent.getByRole('link',{name:/手录原单/}).click()
  await expect(page.locator('.ant-drawer-content:visible')).toContainText(code+'-PROMO')
  await page.goBack()
  await expect(page.getByRole('region',{name:'费用来源明细'}).getByRole('listitem')).toHaveCount(2)
  const device=await browser.newContext({baseURL,isMobile:true,hasTouch:true,viewport:{width:390,height:844}})
  try {
    const phone=await device.newPage()
    await login(phone)
    await navigate(phone,'财务管理','经营费用月报',true)
    const summary=await find(phone,'2026-12')
    await expect(summary).toContainText('60.00')
    await expect(summary).toContainText('待核 1 笔')
    const detail=phone.getByRole('region',{name:'费用来源明细'})
    const shared=detail.getByRole('listitem').filter({hasText:code+'-BANK-S'})
    await shared.getByText('关联手录（2 笔）',{exact:true}).click()
    await expect(shared.locator('details[open] a')).toHaveCount(2)
    await expect(shared).not.toContainText(/#\d+/)
    await shared.getByRole('link',{name:/报销原单/}).click()
    await expect(phone.locator('.ant-drawer-content:visible')).toContainText(code+'-BANK-S')
    await phone.goBack()
    await detail.getByRole('button',{name:'只看待核'}).click()
    await expect(detail.getByRole('listitem')).toHaveCount(1)
    await expect(detail).toContainText(code+'-OTHER')
    await expect(detail).toContainText('原单 7.00 元')
    await expect(detail).toContainText('原科目待归类')
    await detail.getByRole('link',{name:/手录原单/}).click()
    await expect(phone.locator('.ant-drawer-content:visible')).toContainText('报表科目待财务核对')
  } finally {await device.close()}
})
