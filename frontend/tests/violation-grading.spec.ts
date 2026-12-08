import {expect,test,type Page} from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function enter(page:Page,role:'ENTRY'|'REVIEW',phone=false){
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(process.env['MBOSS_E2E_VIO_'+role]!)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_VIO_'+role+'_PASSWORD']!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  if(phone) await page.getByRole('button',{name:'打开导航'}).tap()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const project=nav.getByRole('button',{name:'项目管理',exact:true})
  if(await project.getAttribute('aria-expanded')!=='true')await project.click()
  await openWorkflowEntry(nav, '班次违规')
  await expect(page.getByRole('heading',{name:'班次违规',exact:true})).toBeVisible()
}
const drawer=(page:Page)=>page.locator('.ant-drawer-content:visible')
async function closeDrawer(page:Page) {
  const current=drawer(page)
  await current.getByRole('button',{name:/Close|关闭/}).click();await expect(current).toBeHidden()
}
async function submit(page:Page,slot:'A'|'B',point:string){
  await page.getByRole('button',{name:'登记班次违规',exact:true}).click()
  const form=page.getByRole('dialog')
  await form.getByLabel('班次业务日').fill(process.env['MBOSS_E2E_VIO_'+slot+'_DAY']!)
  await form.getByLabel('实际参与人').selectOption(process.env['MBOSS_E2E_VIO_'+slot]!)
  await form.getByLabel('考核点').fill(point)
  await form.getByLabel('事实说明').fill('核对本班平台提示')
  await form.getByLabel('原始凭据').fill(slot+'-'+point)
  const reply=page.waitForResponse(r=>r.url().endsWith('/violations/register/')&&r.request().method()==='POST')
  await form.getByRole('button',{name:'提交复核'}).click()
  const response=await reply
  expect(response.status()).toBe(200)
  const {id}=await response.json()
  await expect(form).toBeHidden()
  await expect(drawer(page)).toContainText(slot+'-'+point)
  await expect(drawer(page).getByRole('button',{name:'确认违规原单'})).toHaveCount(0)
  await closeDrawer(page)
  return id as number
}
async function read(page:Page,id:number){
  await Promise.all([page.waitForResponse(r=>r.url().includes('/api/pm/violations/?')),
    page.getByRole('button',{name:'刷新',exact:true}).click()])
  const row=page.locator('tr[data-row-key="'+id+'"]')
  for(let i=0;i<15 && !await row.count();i++){
    const next=page.locator('.ant-pagination-next:not(.ant-pagination-disabled)')
    if(!await next.count())break
    const response=page.waitForResponse(r=>r.url().includes('/api/pm/violations/?'))
    await next.click();await response
  }
  await expect(row).toBeVisible()
  await row.getByRole('button',{name:/查看详情|^详情$/}).click()
  await expect(drawer(page)).toBeVisible()
}
async function approve(page:Page,id:number,count:number,level:string){
  await read(page,id)
  await drawer(page).getByRole('button',{name:'确认违规原单'}).click()
  const form=page.getByRole('dialog')
  await expect(form).toContainText('1 次 / '+count+' 次')
  await expect(form).toContainText(level+' 级')
  await form.getByLabel('复核意见').fill('已核对两项目的当班人员及平台原单')
  await form.getByRole('button',{name:'确认违规原单',exact:true}).tap()
  await expect(form).toBeHidden()
  await expect(drawer(page)).toContainText('已核对两项目的当班人员及平台原单')
  await closeDrawer(page)
}

test('运营登记同一员工两项目违规，手机独立复核累计并回查旧规则',async({page,browser,baseURL})=>{
  test.setTimeout(120000)
  const point='平台商品说明-'+process.env.MBOSS_E2E_VIO_A
  await enter(page,'ENTRY')
  const a=await submit(page,'A',point)
  const phone=await browser.newContext({baseURL,viewport:{width:390,height:844},hasTouch:true,isMobile:true,deviceScaleFactor:2})
  try{
    const reviewer=await phone.newPage()
    await enter(reviewer,'REVIEW',true)
    await approve(reviewer,a,1,'1')
    const b=await submit(page,'B',point)
    await approve(reviewer,b,2,'2')
    await read(page,b)
    await drawer(page).getByRole('button',{name:'更正违规原单'}).click()
    const form=page.getByRole('dialog')
    await form.getByLabel('实际处理').selectOption('STOP_STREAM')
    await form.getByLabel('停播分钟数').fill('4320')
    await form.getByLabel('更正原因').fill('补入平台停播三天的通知')
    const revised=page.waitForResponse(r=>r.url().endsWith('/'+b+'/revise/')&&r.request().method()==='POST')
    await form.getByRole('button',{name:'提交复核'}).click()
    const result=await revised
    expect(result.status()).toBe(200)
    const updated=await result.json()
    await expect(form).toBeHidden()
    await approve(reviewer,updated.id,2,'5')
    await reviewer.getByRole('button',{name:'分级规则',exact:true}).click()
    const rules=reviewer.getByRole('dialog')
    await expect(rules).toContainText('恰好 3 天按 5 级')
    if(process.env.MBOSS_E2E_VIO_CONFIG==='1'){
      await rules.getByRole('button',{name:'修改分级规则'}).tap()
      await rules.getByLabel('累计自然日数').fill('7')
      await rules.getByLabel('恰好达到分界时').selectOption('6')
      await rules.getByLabel('变更说明').fill('隔离项目试行七天累计')
      await rules.getByRole('button',{name:'发布新版本'}).tap()
      await expect(rules).toContainText('V2 当前规则')
      await expect(rules).toContainText('V1 历史规则')
    } else {
      await expect(rules.getByRole('button',{name:'修改分级规则'})).toHaveCount(0)
    }
    await rules.getByRole('button',{name:/Close|关闭/}).tap()
    await read(reviewer,updated.id)
    await expect(drawer(reviewer)).toContainText('恰好 3 天按 5 级')
    await expect(drawer(reviewer)).toContainText('补入平台停播三天的通知')
    await drawer(reviewer).getByRole('button',{name:'查看上一版原单'}).tap()
    await expect(drawer(reviewer)).toContainText('B-'+point)
    await expect(drawer(reviewer)).not.toContainText('补入平台停播三天的通知')
  } finally {await phone.close()}
})
