import { expect, test, type Page, type Locator } from '@playwright/test'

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
  await nav.getByRole('link',{name,exact:true}).click()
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

test('财务选择同一笔实付，手机确认后回查项目月结',async({page,browser,baseURL})=>{
  test.setTimeout(110000)
  const code=process.env.MBOSS_E2E_SALES_CODE!
  const bill=code+'-AD', bank=code+'-BANK', reason='按银行回单核实为同一笔推广付款'
  await login(page)
  await navigate(page,'财务管理','经营费用补录')
  const filter=async (p:Page)=>{
    const filtered=p.waitForResponse(response => new URL(response.url()).searchParams.get('voucher_no')===bill && response.ok())
    await p.getByLabel('凭据号',{exact:true}).fill(bill)
    await p.getByLabel('凭据号',{exact:true}).press('Enter')
    await filtered
  }
  await filter(page)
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
    await filter(screen)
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
    await expect(project).toContainText(bank)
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
