/** 用本项目的负责人和部门经理分别登录，核对驳回、再次提报和正式生效。 */
import { expect, test, type Page } from '@playwright/test'

async function openProject(page:Page, role?:'lead'|'manager') {
  if (role) {
    await page.goto('/login')
    await page.getByLabel('登录名',{exact:true}).fill('health_'+role)
    await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_HEALTH_'+role.toUpperCase()+'_PASSWORD']!)
    await page.getByRole('button',{name:'登录',exact:true}).click()
    const nav=page.getByRole('navigation',{name:'主导航'})
    const group=nav.getByRole('button',{name:'项目管理',exact:true})
    if(await group.getAttribute('aria-expanded')!=='true') await group.click()
    await nav.getByRole('link',{name:'项目档案',exact:true}).click()
  } else await page.reload()
  const row=page.getByRole('row').filter({hasText:'健康灯复核样例'})
  await row.getByRole('button',{name:'查看项目详情'}).click()
  const panel=page.getByRole('region',{name:'项目健康灯'})
  await expect(panel.getByRole('heading',{name:'提报记录',exact:true})).toBeVisible()
  return panel
}

test('负责人提报健康灯，由本项目当前部门经理驳回或通过',async({page,browser})=>{
  test.setTimeout(120000)
  const lead=await openProject(page,'lead')
  async function propose(color:string,reason:string) {
    await lead.getByRole('button',{name:'提报健康灯'}).click()
    const dialog=page.getByRole('dialog',{name:'提报健康灯'})
    await dialog.getByRole('radio',{name:color}).check()
    await expect(dialog.getByRole('button',{name:'提交提报'})).toBeDisabled()
    await dialog.getByRole('textbox',{name:'提报原因'}).fill(reason)
    await dialog.getByRole('button',{name:'提交提报'}).click()
    await expect(dialog).toBeHidden()
    await expect(lead.locator('.pending')).toContainText(reason)
    await expect(lead.getByRole('button',{name:'通过提报'})).toHaveCount(0)
  }
  await propose('黄灯 · 数据异常','平台回传数据有差异')
  await expect(page.locator('.project-info')).toContainText('尚未标记')
  const other=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try {
    const reviewer=await other.newPage()
    let manager=await openProject(reviewer,'manager')
    await manager.getByRole('button',{name:'驳回提报'}).click()
    const reject=reviewer.getByRole('dialog',{name:'驳回提报'})
    await reject.getByRole('textbox',{name:'驳回原因'}).fill('请补充平台对账单')
    await reject.getByRole('button',{name:'确认驳回'}).click()
    await expect(manager.getByText('已驳回',{exact:true})).toBeVisible()
    await openProject(page)
    await expect(lead).toContainText('请补充平台对账单')
    await propose('红灯 · 严重异常或亏损','复核对账单后确认项目亏损')
    manager=await openProject(reviewer)
    await manager.getByRole('button',{name:'通过提报'}).click()
    const approve=reviewer.getByRole('dialog',{name:'通过提报'})
    await expect(approve).toContainText('复核对账单后确认项目亏损')
    await approve.getByRole('button',{name:'确认通过'}).click()
    await expect(manager.getByText('已通过',{exact:true})).toBeVisible()
    await expect(reviewer.locator('.project-info')).toContainText('红灯 · 严重异常或亏损')
    await openProject(page)
    await page.setViewportSize({width:390,height:820})
    await expect(page.locator('.project-info')).toContainText('红灯 · 严重异常或亏损')
    await expect(lead.getByText('已通过',{exact:true})).toBeVisible()
    expect(await lead.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true)
  } finally {await other.close()}
})
