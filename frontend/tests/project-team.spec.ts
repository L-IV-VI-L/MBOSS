/** 真实工作台从无人项目到两个实岗共享同一方案版本。 */
import { expect, test } from '@playwright/test'

test('建档后从项目详情关联人员、创建方案并给另一角色复用', async ({page}) => {
  test.setTimeout(120000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()

  await page.goto('/pm/rooms')
  await page.getByRole('button',{name:'新建直播间'}).click()
  const modal = page.locator('.ant-modal:visible')
  // 18–20 号由台账布局和多选回归使用，本场景独立使用 17 号。
  await modal.locator('#business-room_code').fill('17')
  await modal.locator('#business-name').fill('项目人员联验房间')
  await modal.getByRole('button',{name:'提交'}).click()
  await expect(modal).toBeHidden()
  async function select(id:string, text:string) {
    await modal.locator('#'+id).click()
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:text}).first().click()
  }
  const month = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
  await page.goto('/pm/projects')
  await page.getByRole('button',{name:'创建项目'}).click()
  await modal.locator('#business-name').fill('项目详情人员联验')
  await select('business-client_id','联验品牌')
  await select('business-department_id','联验部门')
  await select('business-room_ids','项目人员联验房间')
  await modal.locator('#business-starts_on').fill(month+'-01')
  await modal.locator('#business-target_month').fill(month)
  for (const field of ['target_gsv','target_settlement','target_roi','base_service_fee','commission_rate'])
    await modal.locator('#business-'+field).fill(field==='commission_rate' ? '0.1' : '1')
  await modal.getByRole('button',{name:'提交',exact:true}).click()
  const drawer = page.locator('.ant-drawer-content:visible')
  await expect(drawer.getByText('项目详情人员联验',{exact:true})).toBeVisible()
  await expect(drawer.getByText('暂无可见的项目人员。')).toBeVisible()
  for (const role of ['内容','运营']) {
    await drawer.getByRole('button',{name:'关联人员',exact:true}).click()
    await select('team-employee','测试主播')
    await select('team-role',role)
    await modal.locator('#team-from').fill(month+'-01')
    await modal.getByRole('button',{name:'保存',exact:true}).click()
    await expect(drawer.locator('li').filter({hasText:'测试主播'}).filter({hasText:role})).toBeVisible()
  }
  const member = (role:string) => drawer.locator('li').filter({hasText:'测试主播'}).filter({hasText:role})
  await member('内容').getByRole('button',{name:'创建并绑定 ROI 方案'}).click()
  await modal.locator('#team-plan_name').fill('项目内容 ROI 联验')
  await select('team-payout_mode','仅核对 ROI')
  for (const [key,value] of Object.entries({sample_gsv:'200',sample_spend:'100',expected_roi:'2',from:month+'-01'}))
    await modal.locator('#team-'+key).fill(value)
  await modal.getByRole('button',{name:'保存',exact:true}).click()
  await expect(member('内容')).toContainText('绩效方案 · 项目内容 ROI 联验')
  await member('运营').getByRole('button',{name:'绑定已有方案'}).click()
  await select('team-plan','项目内容 ROI 联验')
  await modal.locator('#team-from').fill(month+'-01')
  await modal.getByRole('button',{name:'保存',exact:true}).click()
  await expect(member('运营')).toContainText('绩效方案 · 项目内容 ROI 联验')
  await drawer.getByRole('button',{name:/Close|关闭/}).click()
  const listed = page.waitForResponse(r=>r.url().includes('/api/pm/projects/?') && r.request().method()==='GET')
  await page.reload()
  await listed
  await expect(page.locator('.ant-spin-spinning')).toHaveCount(0)
  const row = page.getByRole('row').filter({hasText:'项目详情人员联验'})
  // 项目按主键分页，建档项目可位于后续页。
  while (!await row.count() && await page.locator('.ant-pagination-next:not(.ant-pagination-disabled)').count()) {
    const next = page.waitForResponse(r=>r.url().includes('/api/pm/projects/?') && r.request().method()==='GET')
    await page.locator('.ant-pagination-next button').click()
    await next
    await expect(page.locator('.ant-spin-spinning')).toHaveCount(0)
  }
  await row.getByRole('button',{name:'查看项目详情'}).click()
  await expect(member('运营')).toContainText('绩效方案 · 项目内容 ROI 联验')
  await page.setViewportSize({width:375,height:760})
  await expect(drawer.getByRole('heading',{name:'项目人员'})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1)).toBeTruthy()
})
