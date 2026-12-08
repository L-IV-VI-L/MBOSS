/** 项目关联的部门经理、单部门经办人与跨部门复核人分别登录实际工作台。 */
import {expect,test,type Page} from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function show(page:Page,user:string){
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('transfer_'+user)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_TRANSFER_'+user.toUpperCase()]!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const group=nav.getByRole('button',{name:'项目管理',exact:true})
  if(await group.getAttribute('aria-expanded')!=='true') await group.click()
  await openWorkflowEntry(nav, '项目档案')
  await page.getByRole('row').filter({hasText:'转部门联验项目'}).getByRole('button',{name:'查看项目详情'}).click()
  await page.getByRole('tab',{name:'转部门',exact:true}).click()
  return page.getByRole('region',{name:'项目转部门'})
}

test('该项目的部门经理提报转部门，另一名可管理两部门的授权人复核',async({page,browser})=>{
  test.setTimeout(120000)
  const panel=await show(page,'manager')
  await panel.getByRole('button',{name:'提报转部门'}).click()
  const modal=page.getByRole('dialog',{name:'提报转部门'})
  await modal.getByRole('combobox').fill('转入样例部')
  await page.locator('.ant-select-item-option:visible').filter({hasText:'转入样例部'}).click()
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date())
  await modal.getByLabel('指定生效日').fill(today)
  await modal.getByLabel('变更原因').fill('业务交接已核对')
  await modal.getByRole('button',{name:'提交提报'}).click()
  await expect(modal).toBeHidden()
  await expect(panel.locator('.active')).toContainText('转出样例部 → 转入样例部')
  await expect(panel.getByRole('button',{name:'通过转部门'})).toHaveCount(0)
  const limited=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  const full=await browser.newContext({baseURL:process.env.MBOSS_FRONTEND_URL})
  try{
    const other=await show(await limited.newPage(),'one_side')
    await expect(other.locator('.active')).toContainText('待复核')
    await expect(other.getByRole('button',{name:'通过转部门'})).toHaveCount(0)
    const reviewer=await full.newPage()
    const review=await show(reviewer,'reviewer')
    await review.getByRole('button',{name:'通过转部门'}).click()
    const confirm=reviewer.getByRole('dialog',{name:'通过转部门'})
    await expect(confirm).toContainText('业务交接已核对')
    await confirm.getByRole('button',{name:'确认通过'}).click()
    await expect(review.getByText('已生效',{exact:true})).toBeVisible()
    await reviewer.getByRole('tab',{name:'项目概况'}).click()
    await expect(reviewer.locator('.project-info')).toContainText('转入样例部')
    await reviewer.setViewportSize({width:390,height:820})
    await reviewer.getByRole('tab',{name:'转部门',exact:true}).click()
    await expect(review).toContainText('已生效')
    expect(await review.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true)
  }finally{await limited.close();await full.close()}
})
