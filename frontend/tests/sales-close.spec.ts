/** 部门经理填月合计，财务核对实际来源并用模拟手机回查两张等额凭据。 */
import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function signIn(page: Page, role: 'MANAGER' | 'FINANCE') {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env['MBOSS_E2E_SALES_'+role]!)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_SALES_'+role+'_PASSWORD']!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'登录',exact:true})).toHaveCount(0)
}

async function openMenu(page: Page, name: string, mobile = false) {
  if (mobile) await page.getByRole('button',{name:'打开导航'}).click()
  const nav = page.getByRole('navigation',{name:'主导航'})
  const projects = nav.getByRole('button',{name:'项目管理',exact:true})
  if (await projects.getAttribute('aria-expanded') !== 'true') await projects.click()
  await openWorkflowEntry(nav, name)
}

test('经理报一千元，财务按两张各五百元的原单确认项目利润', async ({page,browser,baseURL}) => {
  test.setTimeout(110000)
  const code = process.env.MBOSS_E2E_SALES_CODE!
  const company = '销售费用核对·'+code
  await signIn(page,'MANAGER')
  await openMenu(page,'项目档案')
  await page.getByRole('row').filter({hasText:company}).getByRole('button',{name:'查看项目详情'}).click()
  await page.getByRole('tab',{name:'销售费用'}).click()
  const panel = page.getByRole('region',{name:'项目销售费用'})
  await panel.locator('input[type=month]').fill('2026-11')
  await panel.getByRole('button',{name:'查询',exact:true}).click()
  await panel.getByRole('button',{name:'登记费用'}).click()
  const editor = panel.getByRole('form',{name:'登记销售费用'})
  await editor.getByLabel('本月费用总额（元）').fill('1000')
  const basis = '已核对两张推广凭据 '+code
  await editor.getByLabel('登记或更正依据').fill(basis)
  await editor.getByRole('button',{name:'保存费用'}).click()
  await expect(panel.getByRole('listitem')).toContainText(basis)

  const phone = await browser.newContext({baseURL,isMobile:true,hasTouch:true,viewport:{width:390,height:844}})
  try {
    const screen = await phone.newPage()
    await signIn(screen,'FINANCE')
    await openMenu(screen,'项目月结核对',true)
    await screen.locator('input[type=month]').fill('2026-11')
    const row = screen.getByRole('row').filter({hasText:company})
    await row.getByRole('button',{name:'确认项目月结',exact:true}).click()
    const dialog = screen.getByRole('dialog',{name:'确认项目月结'})
    const reference = dialog.getByRole('region',{name:'部门经理销售费用汇总'})
    await expect(reference).toContainText('1000.00 元')
    await expect(reference).toContainText(basis)
    await dialog.getByLabel('销售费用处理').selectOption('INCLUDE')
    await dialog.getByRole('button',{name:'试算成本和利润'}).click()
    const preview = dialog.getByRole('region',{name:'月结试算'})
    for (const [label, value] of [['销售费用','1000.00'],['人工成本','1000.00'],['总成本','2000.00'],['项目利润','10000.00']]) {
      await expect(preview.getByText(label,{exact:true}).locator('..').locator('dd')).toHaveText(value+' 元')
    }
    await dialog.getByRole('checkbox').check()
    // 读取列表在保存后真实刷新的结果编号，同额项目也能准确找到本次月结。
    const refreshed = screen.waitForResponse(response => response.request().method()==='GET' &&
      new URL(response.url()).pathname==='/api/pm/close-reviews/' && response.ok())
    await dialog.getByRole('button',{name:'确认月结',exact:true}).click()
    await expect(dialog).toBeHidden()
    const review = (await (await refreshed).json()).results.find((entry:{project_name:string})=>entry.project_name===company)
    expect(review?.base_result_id).toBeGreaterThan(0)
    await openMenu(screen,'项目月结',true)
    const result = screen.getByRole('row').filter({has:screen.getByRole('cell',{name:'10000.00',exact:true})})
    await result.and(screen.locator('tr[data-row-key="'+review.base_result_id+'"]')).getByRole('button',{name:'查看来源和版本'}).click()
    const drawer = screen.locator('.ant-drawer-content:visible')
    const sources = drawer.getByRole('heading',{name:'本版采用的来源记录'}).locator('..')
    const lines = sources.getByRole('row').filter({hasText:'销售费用'})
    await expect(lines).toHaveCount(2)
    const values = new Set<string>()
    for (let index=0;index<2;index++) {
      await lines.nth(index).getByRole('button',{name:'打开原始依据'}).click()
      await expect(drawer).toContainText('所用经营费用原单')
      const voucher = drawer.getByText(new RegExp('^'+code+'-(?:AD|PROMO)$'))
      values.add(await voucher.innerText())
      await drawer.getByRole('button',{name:'返回月结版本'}).click()
    }
    expect([...values].sort()).toEqual([code+'-AD',code+'-PROMO'])
  } finally { await phone.close() }
})
