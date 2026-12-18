import {expect,test,type Locator,type Page} from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function enter(page:Page, role:'ENTRY'|'REVIEW', mobile=false) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env['MBOSS_E2E_SWAP_'+role]!)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_SWAP_'+role+'_PASSWORD']!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  if (mobile) await page.getByRole('button',{name:'打开导航'}).tap()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const project=nav.getByRole('button',{name:'项目管理',exact:true})
  if (await project.getAttribute('aria-expanded')!=='true') await project.click()
  await openWorkflowEntry(nav, '排班')
  const ledger=page.getByRole('button',{name:'排班台账',exact:true})
  const shift=page.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SWAP_SHIFT+'"]')
  await expect(ledger.or(shift).first()).toBeVisible()
  if (await ledger.isVisible()) await ledger.click()
}
async function action(page:Page,row:Locator,label:string) {
  await expect(row).toBeVisible()
  const direct=row.getByRole('button',{name:label,exact:true})
  if (await direct.count()) await direct.click()
  else {
    await row.getByRole('button',{name:/更多操作|^操作$/}).click()
    await page.getByRole('menuitem',{name:label,exact:true}).click()
  }
}

test('已发布班次更换场控，经理独立核准，重新发布后可分别查看两版人员',async({page,browser,baseURL})=>{
  test.setTimeout(115000)
  const release=process.env.MBOSS_E2E_SWAP_RELEASE!
  const row=(p:Page)=>p.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SWAP_SHIFT+'"]')
  await enter(page,'ENTRY')
  await action(page,row(page),'更换班次人员')
  const form=page.getByRole('dialog')
  await form.getByLabel('原排班人员').selectOption({label:'场控 · 交班场控'})
  const choice=form.getByLabel('接替人员').getByRole('option').filter({hasText:'接班场控'})
  await expect(choice).toHaveCount(1)
  await form.getByLabel('接替人员').selectOption((await choice.getAttribute('value'))!)
  await form.getByLabel('换人原因').fill('运营补记已发布班次的人员变更')
  await form.getByRole('button',{name:'提交换人申请'}).click()
  await expect(form).toBeHidden()
  const desktop=process.env.MBOSS_E2E_JOB_PRESETS==='1'
  const reviewer=await browser.newContext(desktop ? {baseURL,viewport:{width:1440,height:960}}
    : {baseURL,viewport:{width:390,height:844},hasTouch:true,isMobile:true,deviceScaleFactor:2})
  try {
    const review=await reviewer.newPage()
    await enter(review,'REVIEW',!desktop)
    await action(review,row(review),'通过改班申请')
    const sheet=review.getByRole('dialog')
    await expect(sheet.locator('section').filter({hasText:'原计划'})).toContainText('交班场控')
    await expect(sheet.locator('section').filter({hasText:'拟改计划'})).toContainText('接班场控')
    await sheet.getByLabel('审核说明').fill('已与交接双方核对')
    const approve=sheet.getByRole('button',{name:/确认通过|通过改班申请|确定/})
    if(desktop) await approve.click()
    else await approve.tap()
    await expect(sheet).toBeHidden()
  } finally {await reviewer.close()}
  await page.reload()
  await page.getByRole('navigation',{name:'排班视图'}).getByRole('link',{name:'发布记录',exact:true}).click()
  const first=page.getByRole('row').filter({hasText:'换班验收初版 '+release})
  await action(page,first,'重新发布')
  const plan=form.locator('label.release-plan').filter({hasText:'换班验收直播间 '+release})
  await expect(plan).toContainText('接班场控')
  await plan.getByRole('checkbox').check()
  await form.getByLabel('发布备注').fill('换人复核完成 '+release)
  await form.getByRole('button',{name:'确认发布'}).click()
  await expect(form).toBeHidden()
  for (const [batch,person] of [[first,'交班场控'],[page.getByRole('row').filter({hasText:'换人复核完成 '+release}),'接班场控']] as const) {
    await action(page,batch,'查看发布快照')
    const drawer=page.locator('.ant-drawer-content:visible')
    await expect(drawer.getByLabel('计划人员',{exact:true})).toContainText(person)
    await drawer.getByRole('button',{name:/Close|关闭/}).click()
  }
})
