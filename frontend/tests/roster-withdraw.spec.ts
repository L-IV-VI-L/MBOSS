/** 管理员在正式花名册撤销误建样本，错误验密、状态冲突和取消均保留档案。 */
import { expect, test } from '@playwright/test'

test('撤销误建首次入职需要本人密码，撤销后移出花名册并保留审计', async ({page})=>{
  const password = process.env.MBOSS_E2E_ADMIN_PASSWORD!
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  const positions = await (await page.request.get('/api/hr/positions/?page_size=100')).json()
  const position = positions.results.find((item:{is_active:boolean})=>item.is_active)
  expect(position).toBeTruthy()
  const roster = '/api/hr/employees/'
  const token = (await (await page.request.get('/api/core/auth/csrf/')).json()).csrf_token
  const send = (url:string,data:unknown)=>page.request.post(url,{headers:{'X-CSRFToken':token},data})
  const employee = {full_name:'误建撤销联验',position_id:position.id,department_id:position.department_id,
    employment_type_code:'REGULAR',hired_on:'2025-01-02'}
  expect((await send(roster,employee)).status()).toBe(204)
  const entries = await (await page.request.get(roster+'?search='+encodeURIComponent(employee.full_name))).json()
  const original = entries.results[0]
  await page.goto('/hr/employees')
  const filter = page.getByRole('form',{name:'花名册筛选'})
  await filter.getByLabel('姓名或工号').fill(original.employee_no)
  await filter.getByRole('button',{name:'查询'}).click()
  const row = page.getByRole('row').filter({hasText:original.employee_no})
  const modal = page.getByRole('dialog',{name:'撤销误建入职'})
  async function open() {
    await row.getByRole('button',{name:'更多操作'}).click()
    await page.getByRole('menuitem',{name:'撤销误建入职'}).click()
    await expect(modal).toContainText(original.employee_no)
  }
  await open()
  for (const width of [375,768,1024,1440]) {
    await page.setViewportSize({width,height:900})
    await expect(modal.getByLabel('撤销原因')).toBeInViewport()
    await expect(modal.getByRole('button',{name:'取消'})).toBeInViewport()
  }
  await page.evaluate(()=>{document.documentElement.style.zoom='2'})
  await modal.getByRole('button',{name:'取消'}).scrollIntoViewIfNeeded()
  await expect(modal.getByRole('button',{name:'取消'})).toBeInViewport()
  await page.keyboard.press('Escape')
  await expect(modal).toBeHidden()
  await page.evaluate(()=>document.documentElement.style.removeProperty('zoom'))
  await expect(row).toBeVisible()
  await open()
  await modal.getByLabel('撤销原因').fill('重复录入')
  await modal.getByLabel('管理员当前密码').fill('mistyped-sample')
  await modal.getByRole('button',{name:'确认撤销'}).click()
  await expect(modal.getByRole('alert')).toContainText('校验未通过')
  await expect(modal.getByLabel('管理员当前密码')).toHaveValue('')
  await page.setViewportSize({width:390,height:844})
  await expect(modal.getByRole('button',{name:'确认撤销'})).toBeInViewport()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true)
  await page.screenshot({path:'../.cache/frontend-preview/roster-withdraw-mobile.png'})
  await modal.getByLabel('管理员当前密码').fill(password)
  await modal.getByRole('button',{name:'确认撤销'}).click()
  await expect(modal).toBeHidden()
  await expect(row).toHaveCount(0)
  const after = await (await page.request.get(roster+'?search='+encodeURIComponent(original.employee_no))).json()
  expect(after.count).toBe(0)
  const audit = await page.request.get('/api/infra/audit/?action=policy.write&resource_code=hr.employee.action.withdraw_hire')
  expect(audit.status()).toBe(200)
  const events = (await audit.json()).results
  expect(events.some((event:{target_id:string})=>String(event.target_id)===String(original.id))).toBe(true)
  await page.setViewportSize({width:1280,height:900})
  // 弹窗打开后档案发生变更，提交时须重新检查。
  expect((await send(roster,{...employee,full_name:'建档后已办理'+'W'.repeat(54)})).status()).toBe(204)
  const next = (await (await page.request.get(roster+'?search='+encodeURIComponent('建档后已办理'))).json()).results[0]
  await filter.getByLabel('姓名或工号').fill(next.employee_no)
  await filter.getByRole('button',{name:'查询'}).click()
  await page.getByRole('row').filter({hasText:next.employee_no}).getByRole('button',{name:'更多操作'}).click()
  await page.getByRole('menuitem',{name:'撤销误建入职'}).click()
  await page.setViewportSize({width:375,height:812})
  expect(await modal.locator('.ant-modal-body').evaluate(body=>body.scrollWidth<=body.clientWidth)).toBe(true)
  const bind = roster+next.id+'/bind_account/'
  const candidates = await (await page.request.get(bind+'options/?q=browser_scheme_link')).json()
  const account = candidates.results.find((item:{username:string})=>item.username==='browser_scheme_link')
  expect(account).toBeTruthy()
  expect((await send(bind,{account_id:account.id})).status()).toBe(204)
  await modal.getByLabel('撤销原因').fill('核对误建')
  await modal.getByLabel('管理员当前密码').fill(password)
  await modal.getByRole('button',{name:'确认撤销'}).click()
  await expect(modal.getByRole('alert')).toContainText('已有后续业务')
  await expect(modal.getByRole('button',{name:'确认撤销'})).toBeDisabled()
  await modal.getByRole('button',{name:'取消'}).click()
  await expect(page.getByRole('row').filter({hasText:next.employee_no})).toBeVisible()
})
