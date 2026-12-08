import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

test('项目排班打开五班经营日报，逐班及全天 ROI 均显示两位小数', async ({ page }) => {
  await page.goto('/login')
  await page.getByLabel('登录名', { exact: true }).fill('browser_shift_report')
  await page.getByLabel('密码', { exact: true }).fill(process.env.MBOSS_E2E_SHIFT_REPORT_PASSWORD!)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  const nav = page.getByRole('navigation', { name: '主导航' })
  const module = nav.getByRole('button', { name: '项目管理', exact: true })
  await expect(module).toBeVisible()
  if (await module.getAttribute('aria-expanded') !== 'true') await module.click()
  await openWorkflowEntry(nav, '排班')
  const row = page.locator('tr[data-row-key="'+process.env.MBOSS_E2E_SHIFT_REPORT_E+'"]')
  await expect(row).toBeVisible()
  const report = row.getByRole('button', { name: '班次经营日报' })
  if (await report.isVisible()) {
    await report.click()
  } else {
    await row.getByRole('button', { name: /更多操作|操作/ }).click()
    await page.getByRole('menuitem', { name: '班次经营日报' }).click()
  }
  await expect(page.getByRole('heading', { name: '2026-11-11' })).toBeVisible()
  const regions = ['A 班','B 班','C 班','D 班','E 班','全天合计']
  const ratios = ['5.00','0.00','不可计算','2.00','123.46','30.32']
  for (const [index, name] of regions.entries()) {
    const value = page.getByRole('region', { name, exact: true }).getByText('ROI', { exact: true }).locator('+ dd')
    await expect(value).toHaveText(ratios[index])
  }
  await page.setViewportSize({ width: 390, height: 820 })
  const body = page.locator('.ant-drawer-body:visible')
  await expect(body.getByRole('heading', { name: 'E 班' })).toBeVisible()
  expect(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy()
})
test('跨日改班签审对照冻结计划，旧窗口不能办理新的取消申请', async ({page, context, browser}) => {
  test.setTimeout(150000)
  const shiftId = process.env.MBOSS_E2E_SHIFT_REVIEW_ID!
  const operator = await browser.newContext()
  const applicant = await operator.newPage()
  async function login(target:Page, user:string, password:string) {
    await target.goto(new URL('/login',process.env.MBOSS_FRONTEND_URL).href)
    await target.getByLabel('登录名',{exact:true}).fill(user)
    await target.getByLabel('密码',{exact:true}).fill(password)
    await target.getByRole('button',{name:'登录',exact:true}).click()
    await expect(target.getByRole('navigation',{name:'主导航'})).toBeVisible()
  }
  async function choose(target:Page, label:string) {
    const row = target.locator('tr[data-row-key="'+shiftId+'"]')
    await expect(row).toBeVisible()
    const button = row.getByRole('button',{name:label,exact:true})
    if (await button.isVisible()) await button.click()
    else {
      await row.getByRole('button',{name:/更多操作|^操作$/}).click()
      await target.getByRole('menuitem',{name:label,exact:true}).click()
    }
    return target.getByRole('dialog')
  }
  try {
    await login(page,'browser_shift_reviewer',process.env.MBOSS_E2E_SHIFT_REVIEW_PASSWORD!)
    await page.goto('/pm/shifts')
    const other = await context.newPage()
    await other.goto('/pm/shifts')
    const older = await choose(other,'驳回改班申请')
    await older.getByLabel('审核说明').fill('原申请复核说明')
    const dialog = await choose(page,'通过改班申请')
    const before = dialog.getByRole('region',{name:'原计划'}), after = dialog.getByRole('region',{name:'拟改计划'})
    await expect(before).toContainText('00:00')
    await expect(after).toContainText('00:30')
    await expect(after).toContainText('轮班审核主播')
    await expect(dialog).toContainText('补核夜班延长半小时')
    await expect(dialog.getByRole('button',{name:'确认通过'})).toBeDisabled()
    await dialog.getByLabel('审核说明').fill('按夜班记录确认延长半小时')
    await dialog.getByRole('button',{name:'确认通过'}).click()
    await expect(dialog).toBeHidden()

    await login(applicant,'browser_admin',process.env.MBOSS_E2E_ADMIN_PASSWORD!)
    await applicant.goto(new URL('/pm/shifts',process.env.MBOSS_FRONTEND_URL).href)
    const filters = applicant.getByRole('form',{name:'排班筛选'})
    await filters.getByLabel('项目名称').fill('跨日排班复核项目')
    await filters.getByRole('button',{name:'查询',exact:true}).click()
    const cancel = await choose(applicant,'取消排班')
    await cancel.getByLabel('变更依据').fill('运营另报夜班取消')
    await cancel.getByRole('button',{name:'提交',exact:true}).click()
    await expect(cancel).toBeHidden()

    await older.getByRole('button',{name:'确认驳回'}).click()
    await expect(older.getByRole('alert')).toContainText('这份申请已办理或已更换')
    await expect(older.getByRole('button',{name:'确认驳回'})).toBeDisabled()
    await older.getByRole('button',{name:'关闭',exact:true}).last().click()
    await other.setViewportSize({width:390,height:844})
    const latest = await choose(other,'驳回改班申请')
    await expect(latest).toContainText('运营另报夜班取消')
    await expect(latest.getByRole('region',{name:'原计划'})).toContainText('00:30')
    await expect(latest.getByRole('region',{name:'拟改计划'})).toContainText('已取消')
    await expect(latest.getByLabel('审核说明')).toHaveValue('')
    expect(await latest.evaluate(node=>node.scrollWidth<=node.clientWidth+1)).toBe(true)
    await latest.getByLabel('审核说明').fill('夜班已执行，保留计划')
    await latest.getByRole('button',{name:'确认驳回'}).click()
    await expect(latest).toBeHidden()
    const saved = await other.request.get('/api/pm/shifts/'+shiftId+'/')
    expect(await saved.json()).toMatchObject({base_revision_no:2,pending_change_id:null,status_code:'DRAFT'})
  } finally { await operator.close() }
})
