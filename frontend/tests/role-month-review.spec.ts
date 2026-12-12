/** 用三个独立普通岗位从项目档案、月度绩效和票款对账走同一笔结算。 */
import { expect, test, type Page } from '@playwright/test'

async function signIn(page:Page, role:string) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env['MBOSS_E2E_ROLE_'+role]!)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_ROLE_'+role+'_PASSWORD']!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
}

async function projectPage(page:Page) {
  await page.goto('/pm/projects')
  await page.getByRole('row').filter({hasText:'测试品牌 1'}).getByRole('button',{name:'查看项目详情'}).click()
  return page.locator('.ant-drawer-content:visible')
}

test('经理归属两万元后 HR 确认八百元，财务从同笔原单回查跨月补票',async({browser})=>{
  test.setTimeout(120000)
  const pm=await browser.newPage(), hr=await browser.newPage(), fin=await browser.newPage()
  try {
    await signIn(pm,'PM')
    const project=await projectPage(pm)
    await project.getByRole('tab',{name:'月度业绩归属'}).click()
    const sheet=project.getByRole('region',{name:'月度业绩归属'})
    const month=sheet.getByLabel('业务月份')
    const settlement=sheet.getByLabel('财务确认结算')
    await month.fill('2026-12')
    await expect(sheet.getByText('本月暂无可选结算单')).toBeVisible()
    await expect(settlement).toBeDisabled()
    await expect(sheet.getByRole('button',{name:'确认月度归属'})).toHaveCount(0)
    await month.fill('2026-11')
    await expect(sheet.getByText('请选择结算单',{exact:true})).toBeVisible()
    await expect(settlement).toHaveValue('')
    await settlement.selectOption({label:'SET-BROWSER'})
    await expect(sheet.getByLabel('个人结款 测试主播')).toBeVisible()
    // 已选原单后切换月份应清空旧单号，并且只读取一次新月份。
    const reads:string[]=[]
    pm.on('request',r=>{
      if (r.method()==='GET' && r.url().includes('/role-month-basis/?')) reads.push(r.url())
    })
    await month.fill('2026-12')
    await expect(sheet.getByText('本月暂无可选结算单')).toBeVisible()
    expect(reads).toHaveLength(1)
    expect(new URL(reads[0]).searchParams.has('settlement_id')).toBe(false)
    await month.fill('2026-11')
    await settlement.selectOption({label:'SET-BROWSER'})
    await sheet.getByLabel('个人结款 测试主播').fill('20000')
    await expect(sheet).toContainText('待归属余额 80000.00 元')
    await sheet.getByLabel('确认依据').fill('确认本月主播归属两万元')
    await sheet.getByRole('button',{name:'确认月度归属'}).click()
    await expect(sheet).toContainText('最近确认版本 1')

    await signIn(hr,'HR')
    const archive=await projectPage(hr)
    await archive.getByRole('tab',{name:'项目人员'}).click()
    await archive.locator('li').filter({hasText:'测试主播'}).getByRole('button',{name:'按项目角色核算'}).click()
    const review=hr.getByRole('dialog')
    await review.locator('input[type=month]').fill('2026-11')
    await review.locator('#role-settlement').click()
    await hr.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'SET-BROWSER'}).click()
    await review.getByLabel('整月结款覆盖依据').fill('该确认结算覆盖十一月')
    await review.getByRole('button',{name:'核对当月来源'}).click()
    await expect(review).toContainText('800.00 元')
    await expect(review).toContainText('项目归属单 #')
    await review.getByRole('button',{name:'确认月度绩效'}).click()
    await expect(review).toContainText('工资核算可采用绩效结果')

    await signIn(fin,'FINANCE')
    await fin.goto('/finance/reconciliation')
    for(const [month,pending,ticket] of [['2026-11','40000.00','60000.00'],['2026-12','0.00','40000.00']]) {
      await fin.getByLabel('所属月份').fill(month)
      const row=fin.getByRole('row').filter({hasText:'测试品牌 1'})
      await expect(row).toContainText(month)
      await row.getByRole('button',{name:'查看详情'}).click()
      const report=fin.getByRole('region',{name:'按结算单对票款'})
      const cells=report.getByRole('row').filter({hasText:'SET-BROWSER'}).getByRole('cell')
      await expect(cells.nth(1)).toHaveText('100000.00')
      await expect(cells.nth(2)).toHaveText(ticket)
      await expect(cells.nth(4)).toHaveText(pending)
      await expect(cells.nth(5)).toHaveText('0.00')
      await fin.keyboard.press('Escape')
      await expect(report).toHaveCount(0)
    }
  }finally{await Promise.all([pm.close(),hr.close(),fin.close()])}
})
