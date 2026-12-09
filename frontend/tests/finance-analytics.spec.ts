/** 普通财务在跨月结算、补票、退款及核销的同一组原单中验证两个看板。 */
import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

const code=process.env.MBOSS_E2E_ANALYTICS_CODE!
const first=process.env.MBOSS_E2E_ANALYTICS_START!
const second=process.env.MBOSS_E2E_ANALYTICS_END!
const cutoff=process.env.MBOSS_E2E_ANALYTICS_CUTOFF!
async function enter(page:Page, title:string, mobile=false) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env.MBOSS_E2E_ANALYTICS_USER!)
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ANALYTICS_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'登录',exact:true})).toHaveCount(0)
  if(mobile)await page.getByRole('button',{name:'打开导航'}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const finance=nav.getByRole('button',{name:'财务管理',exact:true})
  if(await finance.getAttribute('aria-expanded')!=='true')await finance.click()
  await openWorkflowEntry(nav, title)
  await expect(page.getByRole('heading',{name:title,exact:true})).toBeVisible()
  await page.getByLabel('开始月份',{exact:true}).fill(first)
  await page.getByLabel('结束月份',{exact:true}).fill(second)
  await page.getByLabel('项目名称',{exact:true}).fill(code)
  await page.getByRole('button',{name:'查询',exact:true}).click()
  await expect(page.locator('p[role="status"].query-status')).toContainText('共 2 个项目')
}
const card=(page:Page,key:string)=>page.locator('[data-metric="'+key+'"] strong')
const drawer=(page:Page)=>page.locator('.ant-drawer-content:visible')

test('财务按实际结款与净开票核对两项目，回查补票并保留期间筛选',async({page},info)=>{
  test.setTimeout(100000)
  await enter(page,'收入与开票看板')
  await expect(card(page,'income')).toHaveText('2,000.00')
  await expect(card(page,'invoiced')).toHaveText('1,600.00')
  await expect(card(page,'difference')).toHaveText('400.00')
  const trend=page.getByRole('region',{name:'收入与开票趋势',exact:true})
  await expect(trend).toHaveCSS('background-color','rgb(255, 255, 255)')
  await expect(trend).toHaveCSS('border-radius','20px')
  await trend.getByText('查看逐月金额').click()
  await expect(trend.getByRole('row').filter({hasText:first})).toContainText('700.00')
  await expect(trend.getByRole('row').filter({hasText:second})).toContainText('900.00')
  await page.screenshot({path:info.outputPath('income-invoice-desktop.png')})
  const a=page.getByRole('region',{name:'项目明细',exact:true}).getByRole('row').filter({hasText:'青岚·'+code})
  await a.getByRole('button',{name:'查看原单'}).click()
  const invoice=drawer(page).getByRole('link',{name:new RegExp(code+'-1-INV2')})
  await expect(invoice).toBeVisible()
  await invoice.click()
  await expect(page).toHaveURL(/\/finance\/invoices\?view_original=/)
  await expect(drawer(page)).toContainText(code+'-1-INV2')
  await page.goBack()
  await expect(page.getByLabel('项目名称',{exact:true})).toHaveValue(code)
  await expect(card(page,'income')).toHaveText('2,000.00')
  await page.getByLabel('项目名称',{exact:true}).fill('不存在的项目'+code)
  await page.getByRole('button',{name:'查询',exact:true}).click()
  await expect(page.getByRole('heading',{name:'当前条件下没有可查看的项目'})).toBeVisible()
})

test('财务在窄屏按截至日查未核销及应收余额，并从期末余额查看原单',async({browser,baseURL},info)=>{
  test.setTimeout(100000)
  const context=await browser.newContext({baseURL,viewport:{width:390,height:844},hasTouch:true,isMobile:true})
  try {
    const page=await context.newPage()
    await enter(page,'回款分析看板',true)
    for(const [key,val] of [['net_cash','1,100.00'],['applied','800.00'],['unapplied','300.00'],['balance','1,200.00']]){
      await expect(card(page,key)).toHaveText(val)
    }
    await page.getByLabel('余额截至日').fill(cutoff)
    await page.getByRole('button',{name:'查询',exact:true}).click()
    await expect(card(page,'balance')).toHaveText('500.00')
    await expect(card(page,'unapplied')).toHaveText('200.00')
    await expect(card(page,'net_cash')).toHaveText('1,100.00')
    await expect(card(page,'applied')).toHaveText('800.00')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.screenshot({path:info.outputPath('collections-mobile.png')})
    const openProject=page.getByRole('row').filter({hasText:'青岚·'+code}).getByRole('button',{name:'查看原单'})
    await openProject.click()
    const refund=drawer(page).getByRole('listitem').filter({hasText:'退款'})
    await expect(refund).toContainText('-100.00')
    await refund.getByRole('link').click()
    await expect(page).toHaveURL(/\/finance\/receipts\?view_original=/)
    await expect(drawer(page)).toContainText(code+'-1-REF')
    await page.goBack()
    await expect(card(page,'balance')).toHaveText('500.00')
    await openProject.click()
    const balance=drawer(page).getByRole('listitem').filter({hasText:'截至日应收余额'})
    await expect(balance).toContainText('500.00')
    await balance.getByRole('link').click()
    await expect(page).toHaveURL(/\/finance\/receivables\?view_original=/)
    await expect(drawer(page)).toContainText(code+'-1-AR')
    await expect(drawer(page)).toContainText(cutoff)
  } finally {await context.close()}
})
