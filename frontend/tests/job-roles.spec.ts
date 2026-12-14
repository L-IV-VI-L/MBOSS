/** 在真实会话里核对建号、岗位回显、不同部门与专项权限。只由临时库联验入口调用。 */
import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

const env = process.env
const nav = (page: Page) => page.getByRole('navigation', { name: '主导航', exact: true })
async function login(page: Page, username: string, password: string) {
  page.setDefaultTimeout(10000)
  await page.goto('/login')
  await page.getByLabel('登录名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(nav(page)).toBeVisible()
}

async function open(page: Page, system: string, name: string) {
  const group = nav(page).getByRole('button', { name: system, exact: true })
  if (await group.getAttribute('aria-expanded') === 'false') await group.click()
  await openWorkflowEntry(nav(page), name)
}

test('开户后直接选岗位并核对专项增减，重新打开保留授权', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await login(page, 'browser_admin', env.MBOSS_E2E_ADMIN_PASSWORD!)
  await open(page, '平台设置', '账号管理')
  await page.getByRole('button', { name: '＋ 新建账号' }).click()
  await page.getByText('管理用用户名', { exact: true }).click()
  await page.getByLabel('账号登录名', { exact: true }).fill('browser_job_created')
  await page.getByLabel('显示名称', { exact: true }).fill('岗位联验员工')
  await page.getByLabel('初始密码', { exact: true }).fill(env.MBOSS_E2E_NEW_PASSWORD!)
  const next = page.getByRole('button', { name: '保存并分配角色' })
  await expect(next).toBeDisabled()
  await page.getByRole('dialog').locator('.ant-select').click()
  await page.locator('.ant-select-item-option').filter({ hasText: '联验部门' }).first().click()
  await next.click()
  const dialog = page.getByRole('dialog')
  const summary = dialog.getByRole('complementary', { name: '分配清单' })
  await expect(summary).toContainText('联验部门')
  await expect(summary).toContainText('已选角色 · 0')
  await expect(dialog.getByRole('region', { name: '常用岗位' }).getByRole('checkbox')).toHaveCount(6)
  await expect(dialog.getByRole('region', { name: '专项授权' }).getByRole('checkbox')).toHaveCount(3)
  const personnel = dialog.getByRole('checkbox', { name: 'HR 人事', exact: true })
  const payroll = dialog.getByRole('checkbox', { name: '薪酬绩效', exact: true })
  const preview = dialog.locator('.role-row').filter({ hasText: 'HR 人事' })
  await preview.getByRole('button', { name: '查看权限' }).click()
  await expect(dialog.getByRole('region', { name: '角色授权明细' })).toContainText('本部门')
  await preview.getByRole('button', { name: '收起权限' }).click()
  await personnel.check()
  await payroll.check()
  await expect(summary).toContainText('专项角色')
  await dialog.screenshot({ path: test.info().outputPath('岗位分配.png'), animations: 'disabled' })
  const save = dialog.getByRole('button', { name: '保存角色' })
  await expect(save).toBeInViewport()
  const reopen = page.getByRole('row').filter({ hasText: '岗位联验员工' }).getByRole('button', { name: '分配角色' })
  for (const keepPayroll of [true, false]) {
    if (!keepPayroll) {
      await payroll.uncheck()
      await expect(summary).toContainText('移除')
    }
    await save.click()
    await page.getByRole('button', { name: '确定', exact: true }).click()
    await expect(dialog).toBeHidden()
    await reopen.click()
    await expect(personnel).toBeChecked()
    await expect(payroll).toBeChecked({ checked: keepPayroll })
  }
  const full = dialog.getByRole('region', { name: '系统全功能' })
  await expect(full.getByRole('checkbox')).toHaveCount(3)
  await personnel.uncheck()
  const systems = ['人力资源', '财务管理', '项目管理']
  for (const area of systems) {
    await dialog.locator('.role-filter .ant-select').click()
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({ hasText: area }).click()
    await expect(full.getByRole('checkbox')).toHaveCount(1)
    await full.getByRole('checkbox', { name: area + '全功能' }).check()
  }
  await expect(summary).toContainText('已选角色 · 3')
  await expect(summary).toContainText('不含平台管理权限')
  await save.click()
  await expect(page.getByText(/确认授予所选系统/)).toBeVisible()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(dialog).toBeHidden()
  await reopen.click()
  for (const area of systems) await expect(full.getByRole('checkbox', { name: area + '全功能' })).toBeChecked()
  await expect(personnel).not.toBeChecked()
  await expect(page.locator('.ant-message-notice')).toHaveCount(0)
  await dialog.screenshot({ path: test.info().outputPath('系统全功能.png'), animations: 'disabled' })
})

for (const [code, count, path, button] of [
  ['hr', 15, '/hr/departments', '新建部门'],
  ['finance', 19, '/finance/receipts', '添加回款'],
  ['pm', 23, '/pm/projects', '创建项目'],
] as const) {
  test('系统全功能独立登录、跨部门办事与平台隔离 ' + code, async ({ page }) => {
    await login(page, 'browser_job_full_' + code, env['MBOSS_E2E_JOB_FULL_' + code.toUpperCase() + '_PASSWORD']!)
    const {menus} = await (await page.request.get('/api/rbac/menus/')).json()
    expect(menus).toHaveLength(count)
    expect(menus.every((item: {code: string}) => item.code.startsWith(code + '.'))).toBeTruthy()
    expect((await page.request.get('/api/rbac/roles/')).status()).toBe(403)
    await page.goto(path)
    await page.getByRole('button', {name:button, exact:true}).click()
    const form = page.getByRole('dialog')
    await expect(form).toBeVisible()
    if (code === 'hr') {
      await form.locator('#business-name').fill('全公司权限联验部门')
      const parent = form.locator('#business-parent_id')
      await expect(parent).toBeEnabled()
      await form.locator('.ant-select-selector').filter({ has: page.locator('#business-parent_id') }).click()
      await parent.fill('交接演练部')
      await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'交接演练部'}).first().click()
      await form.getByRole('button', {name:'提交', exact:true}).click()
      await expect(form).toBeHidden()
      await page.goto('/hr/positions')
      await page.getByRole('button', {name:'新建岗位', exact:true}).click()
      const department = form.locator('#business-department_id')
      await department.click()
      await department.fill('全公司权限联验部门')
      await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'全公司权限联验部门'}).first().click()
      await form.getByLabel('岗位名称', {exact:true}).fill('跨部门排班员')
      await form.getByLabel('默认岗级', {exact:true}).fill('5')
      await form.getByRole('button', {name:'提交', exact:true}).click()
      await expect(form).toBeHidden()
      await page.goto('/hr/employees')
      await expect(page.getByRole('button', {name:'批量导入', exact:true})).toBeVisible()
      await page.goto('/hr/attendance-months')
      await expect(page.getByRole('button', {name:'上传出勤表', exact:true})).toBeVisible()
    } else if (code === 'finance') {
      await pick(page, 'project_id', '青禾品牌')
    } else {
      await pick(page, 'department_id', '交接演练部')
      await pick(page, 'client_id', '交接演练客户')
    }
  })
}

test('内置岗位只能维护成员，添加和移除均落库', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 })
  await login(page, 'browser_admin', env.MBOSS_E2E_ADMIN_PASSWORD!)
  await open(page, '平台设置', '角色与权限')
  const table = page.locator('.table-panel')
  const row = table.getByRole('row').filter({ hasText: 'HR 人事' })
  for (let current = 1; current <= 8; current++) {
    await expect(table.locator('tbody tr[data-row-key]').first()).toBeVisible()
    if (await row.count()) break
    const next = table.locator('.ant-pagination-next')
    if (!await next.count() || await next.getAttribute('aria-disabled') === 'true') break
    await next.click()
    await expect(table.locator('.ant-pagination-item-active')).toHaveText(String(current+1))
  }
  await row.getByRole('button', { name: '管理成员' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('tab', { name: '角色成员' })).toBeVisible()
  await expect(dialog.getByRole('tab', { name: '动作与字段' })).toHaveCount(0)
  const search = dialog.getByRole('combobox', { name: '选择账号' })
  await search.click()
  await search.fill('browser_candidate')
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({ hasText: 'browser_candidate' }).click()
  await dialog.getByRole('button', { name: '添加成员' }).click()
  const added = dialog.locator('.member-list li').filter({ hasText: 'browser_candidate' })
  await added.getByRole('button', { name: '移除成员' }).click()
  await page.getByRole('button', { name: '确定', exact: true }).click()
  await expect(added).toHaveCount(0)
  await expect(dialog.locator('.member-list')).toContainText('browser_job_hr')
})

test('出纳只从本部门选项目，登记回款并拒绝工资和权限管理', async ({ page }) => {
  await login(page, 'browser_job_cashier', env.MBOSS_E2E_JOB_CASHIER_PASSWORD!)
  for (const path of ['/api/hr/payroll-runs/', '/api/rbac/roles/', '/api/finance/invoices/']) {
    expect((await page.request.get(path)).status()).toBe(403)
  }
  await open(page, '财务管理', '回款记录')
  await page.getByRole('button', { name: '添加回款' }).click()
  const form = page.getByRole('dialog')
  await form.locator('#business-project_id').click()
  const options = form.locator('.ant-select-dropdown:visible .ant-select-item-option')
  await expect(options.filter({ hasText: '工资分摊项目1' }).first()).toBeVisible()
  await expect(options.filter({ hasText: '青禾品牌' })).toHaveCount(0)
  await options.filter({ hasText: '工资分摊项目1' }).first().click()
  await form.locator('#business-financial_record_key').fill('WEBPAY-RECEIPT')
  await form.locator('#business-collection_amount').fill('650')
  await form.locator('#business-occurred_at').fill('2026-11-10T09:00')
  await form.locator('#business-business_period_month').fill('2026-11')
  await form.locator('#business-settlement_period_month').fill('2026-11')
  await form.getByRole('button', { name: '提交', exact: true }).click()
  await expect(form).toBeHidden()
  await expect(page.getByRole('row').filter({ hasText: 'WEBPAY-RECEIPT' })).toContainText('650.00')
})

async function pick(page: Page, field: string, text: string) {
  const form = page.getByRole('dialog')
  const input = form.locator('#business-' + field)
  await input.click()
  const options = page.locator('.ant-select-dropdown:visible')
    .filter({ has: page.locator('[id="business-' + field + '_list"]') }).locator('.ant-select-item-option')
  await options.filter({ hasText: text }).first().click()
  if (field === 'room_ids' || field === 'host_ids') await input.press('Escape')
}

test('HR 经办建岗和入职，不能代为绑定账号或查看工资', async ({ page }) => {
  await login(page, 'browser_job_hr', env.MBOSS_E2E_JOB_HR_PASSWORD!)
  const form = page.getByRole('dialog')
  await page.goto('/hr/positions')
  await page.getByRole('button', { name: '新建岗位' }).click()
  await pick(page, 'department_id', '浏览器计薪部门')
  await expect(form.locator('#business-code')).toHaveCount(0)
  await form.getByLabel('岗位名称', { exact: true }).fill('岗位入职联验')
  await form.getByLabel('默认岗级', { exact: true }).fill('5')
  await expect(page.locator('.ant-select-dropdown:visible')).toHaveCount(0)
  await form.getByRole('button', { name: '提交' }).click()
  await expect(form).toBeHidden()
  await page.goto('/hr/employees')
  await page.getByRole('button', { name: '登记入职' }).click()
  await form.getByLabel('姓名', { exact: true }).fill('岗位联验新同事')
  await form.getByLabel('入职日期').fill('2026-12-01')
  await pick(page, 'department_id', '浏览器计薪部门')
  await pick(page, 'position_id', '岗位入职联验')
  await pick(page, 'employment_type_code', '正式')
  await form.getByRole('button', { name: '提交', exact: true }).click()
  await expect(form).toBeHidden()
  const roster = await page.request.get('/api/hr/employees/?page_size=100')
  const person = (await roster.json()).results.find((item:{ full_name: string }) => item.full_name === '岗位联验新同事')
  expect(person).toBeDefined()
  expect(person.employee_no).toMatch(/^BROWSER-PAY\.P\d{4,}\.0001$/)
  expect(person.actions).not.toContain('bind_account')
  expect(person).not.toHaveProperty('identity_number')
  expect((await page.request.get('/api/hr/payroll-runs/')).status()).toBe(403)
})

test('运营用可读目录建项目并录入目标，无需授予花名册和客户维护权', async ({ page }) => {
  await login(page, env.MBOSS_DUTY_PREFIX + '_review', env.MBOSS_DUTY_REVIEW_PASSWORD!)
  const form = page.getByRole('dialog')
  await page.goto('/pm/projects')
  await page.getByRole('button', { name: '创建项目' }).click()
  await form.locator('#business-name').fill('岗位开项联验')
  await pick(page, 'client_id', '交接演练客户')
  await pick(page, 'department_id', '交接演练部')
  await pick(page, 'room_ids', '岗位开项试播间')
  await form.locator('#business-starts_on').fill(env.MBOSS_DUTY_DAY!)
  await pick(page, 'leader_id', '场控小李')
  await pick(page, 'host_ids', '主播甲')
  const roomStaff = form.getByRole('region',{name:'直播间排班人员'})
  await expect(roomStaff).toContainText('自动关联')
  const control=roomStaff.locator('input[role="combobox"]')
  await control.click()
  await control.fill('场控小李')
  const popup=form.locator('.ant-select-dropdown:visible').filter({has:page.locator('[id^="opening-controls-"][id$="_list"]')})
  await popup.locator('.ant-select-item-option').filter({hasText:'场控小李'}).click()
  await control.press('Escape')
  await expect(roomStaff).toContainText('场控小李')
  await form.locator('#business-assessment_note').fill('按月目标核对')
  await form.locator('#business-base_service_fee').fill('1')
  await form.locator('#business-commission_rate').fill('0.1')
  await form.getByRole('button', { name: '下一步' }).click()
  for (const field of ['target_gsv', 'target_settlement', 'target_roi']) {
    await form.locator('#business-' + field).fill('1')
  }
  await form.getByRole('button', { name: '保存项目', exact: true }).click()
  await expect(page.locator('.ant-drawer-content:visible')).toContainText('岗位开项联验')
  const drawer=page.locator('.ant-drawer-content:visible')
  await drawer.getByRole('tab',{name:'项目人员',exact:true}).click()
  await expect(drawer.getByRole('button',{name:'关联人员',exact:true})).toBeVisible()
  for(const employee of ['主播甲','场控小李']){
    const member=drawer.locator('.team-list li').filter({hasText:'岗位开项试播间'}).filter({hasText:employee})
    await expect(member.getByRole('button',{name:'移出直播间'})).toBeVisible()
  }
})

for (const [key, name, menu] of [
  ['first', '场控', '个人 GSV 登记'], ['host', '主播', '个人 GSV 登记'],
  ['review', '项目运营', '项目档案'], ['manager', '部门经理', '项目档案'],
  ['finance', '财务会计', '项目月收入台账'],
]) {
  test(name + '能访问主业务，无法查看工资或分配角色', async ({ page }) => {
    const finance = key === 'finance'
    const username = finance ? 'browser_income_finance' : env.MBOSS_DUTY_PREFIX + '_' + key
    const password = finance ? env.MBOSS_E2E_INCOME_FINANCE_PASSWORD : env['MBOSS_DUTY_' + key.toUpperCase() + '_PASSWORD']
    await login(page, username, password!)
    for (const path of ['/api/hr/payroll-runs/', '/api/rbac/roles/', '/api/core/accounts/']) {
      expect((await page.request.get(path)).status()).toBe(403)
    }
    await open(page, finance ? '财务管理' : '项目管理', menu)
    const title = menu === '个人 GSV 登记' ? '直播业绩登记' : menu
    await expect(page.getByRole('heading', { name: title, exact: true }).first()).toBeVisible()
  })
}
