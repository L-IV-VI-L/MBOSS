/** 用真实财务和项目工作台表单确认结算、实播和个人区间来源。 */
import { expect, test, type Page } from '@playwright/test'

async function openWorkbench(page:Page) {
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
}

async function save(page:Page) {
  const form = page.getByRole('dialog')
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(form).toBeHidden()
}

async function choose(page:Page, field:string, label:string | RegExp) {
  const form = page.getByRole('dialog')
  const input = form.locator('#business-'+field)
  await input.click()
  // 搜索已知标签，使不在首屏虚拟列表中的场次也能像经办人一样选到。
  const search = typeof label === 'string' ? label : label.source.replace(/^\^/, '').replace(/\$$/, '')
  await input.fill(search)
  await form.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:label}).click()
}

test('结算按实际结款月取最终金额，更正草稿保留原确认版',async ({page})=>{
  await openWorkbench(page)
  await page.goto('/finance/income')
  await page.getByRole('button',{name:'登记收入结算'}).click()
  await choose(page,'project_id','联验应收项目 · EDGE-P')
  const form = page.getByRole('dialog')
  for (const [field,value] of Object.entries({settlement_no:'EDGE-SET-JAN',business_period_month:'2027-01',settlement_period_month:'2027-02',
    settled_at:'2027-02-03T10:00:00',settlement_amount:'1300.75',recognized_income_amount:'1234.56',source_reference:'联合签字原单 EDGE-SET-JAN'})) {
    await form.locator('#business-'+field).fill(value)
  }
  await save(page)
  const row = page.getByRole('row').filter({hasText:'EDGE-SET-JAN'})
  await row.getByRole('button',{name:'确认结算收入'}).click()
  await save(page)
  await expect(row).toContainText('已确认')
  await expect(row).toContainText('1300.75')
  await row.getByRole('button',{name:'更正结算收入'}).click()
  const actualSettlement = form.locator('#business-settlement_amount')
  await expect(actualSettlement).toHaveValue('1300.75')
  await actualSettlement.fill('')
  await form.locator('#business-correction_reason').fill('客户申请重新核对最终结款金额')
  await save(page)
  // 清空是一次有依据的更正。原版仍保存 1,300.75，草稿不应把清空误记为零或沿用旧值。
  const incomeRows = await page.request.get('/api/finance/income/?period_month=2027-01')
  expect(incomeRows.ok()).toBeTruthy()
  const versions = (await incomeRows.json()).results.filter((r:{settlement_no:string}) => r.settlement_no === 'EDGE-SET-JAN')
  expect(versions.map((r:{settlement_amount:string|null}) => r.settlement_amount)).toEqual([null, '1300.75'])
  await page.goto('/finance/reconciliation')
  const project = page.getByRole('row').filter({hasText:'联验应收项目'})
  for (const [month, amount] of [['2027-01', '0.00'], ['2027-02', '1300.75']]) {
    await page.getByLabel('所属月份').fill(month)
    await expect(project.getByRole('cell', {name:month, exact:true})).toBeVisible()
    const column = await page.getByRole('columnheader', {name:'当月最终结款收入（元）', exact:true})
      .evaluate(header => (header as HTMLTableCellElement).cellIndex)
    await expect(project.getByRole('cell').nth(column)).toHaveText(amount)
  }
  await project.getByRole('button',{name:'查看详情'}).click()
  await expect(page.locator('.ant-drawer-content:visible')).toContainText('2027-02')
  await expect(page.locator('.ant-drawer-content:visible')).toContainText('1300.75')
})

test('运营经办人从实播、参与段和区间原单确认个人归因',async ({page})=>{
  test.setTimeout(90000)
  await openWorkbench(page)
  async function records(route:string) {
    const response=await page.request.get('/api/pm/'+route+'/?page_size=100')
    expect(response.ok()).toBeTruthy()
    return (await response.json()).results as Record<string,any>[]
  }
  // 只通过查询取得此次种子的选择项编号，所有业务写入均由表单完成。
  const brand=(await records('projects')).find(r=>r.name==='测试品牌 1')!
  const room=(await records('project-rooms')).find(r=>r.project_id===brand.id)!
  const member=(await records('members')).find(r=>r.project_room_id===room.id && r.role_code==='HOST')!
  const start='2027-01-12T09:00:00', end='2027-01-12T10:00:00'
  async function create(route:string,label:string,selects:Record<string,string>,fields:Record<string,string>, marker:string) {
    await page.goto('/pm/'+route)
    await page.getByRole('button',{name:label,exact:true}).click()
    for(const [key,choice] of Object.entries(selects)) await choose(page,key,choice)
    for(const [key,value] of Object.entries(fields)) await page.getByRole('dialog').locator('#business-'+key).fill(value)
    await save(page)
    const row=page.getByRole('row').filter({hasText:marker})
    await row.getByRole('button',{name:'确认',exact:true}).click()
    await save(page)
    await expect(row).toContainText('已确认')
  }
  await create('live-sessions','登记实播场次',{project_room_id:room.object_context.room_code},
    {business_date:'2027-01-12',actual_start_at:start,actual_end_at:end},'2027-01-12')
  const session=(await records('live-sessions')).find(r=>r.business_date==='2027-01-12')!
  await create('participants','登记参与段',{session_id:'2027-01-12 09:00:00',member_id:member.object_context.employee_no},
    {joined_at:start,left_at:end,performance_share:'1'},'2027-01-12')
  const participant=(await records('participants')).find(r=>r.session_id===session.id)!
  await create('live-intervals','登记区间读数',{session_id:'2027-01-12 09:00:00'},
    {interval_start_at:start,interval_end_at:end,gmv:'6000',ad_spend:'2000',source_reference:'EDGE-INTERVAL-JAN'},'EDGE-INTERVAL-JAN')
  const metric=(await records('live-intervals')).find(r=>r.session_id===session.id)!
  await page.goto('/pm/attributions')
  await page.getByRole('button',{name:'登记个人归因',exact:true}).click()
  const form=page.getByRole('dialog')
  await form.getByLabel('业务日期',{exact:true}).fill('2027-01-12')
  await form.getByLabel('实播场次',{exact:true}).selectOption(String(session.id))
  await form.getByLabel('实播参与段',{exact:true}).selectOption(String(participant.id))
  await form.getByLabel('场次经营区间',{exact:true}).selectOption(String(metric.id))
  for(const [key,value] of Object.entries({personal_gsv:'6000',personal_ad_spend:'2000',source_reference:'EDGE-PERSON-JAN'}))
    await form.locator('#business-'+key).fill(value)
  await save(page)
  const original=(await records('attributions')).find(r=>r.source_reference==='EDGE-PERSON-JAN')!
  const line=page.locator('tr[data-row-key="'+original.id+'"]')
  await expect(line).toContainText(member.object_context.employee_name)
  await line.getByRole('button',{name:'确认',exact:true}).click()
  await save(page)
  await expect(line).toContainText('已确认')
})

test('录入同一序列的首末累计读数，确认区间并保留更正依据', async ({ page }) => {
  test.setTimeout(90000)
  await openWorkbench(page)
  const brands = await page.request.get('/api/pm/projects/?page_size=100')
  const brand = (await brands.json()).results.find((r:{name:string}) => r.name === '测试品牌 1')
  const bindings = await page.request.get('/api/pm/project-rooms/?page_size=100')
  const room = (await bindings.json()).results.find((r:{project_id:number}) => r.project_id === brand.id)
  const start='2027-01-13T12:00:00', end='2027-01-13T13:00:00'
  const form=page.getByRole('dialog')
  await page.goto('/pm/live-sessions')
  await page.getByRole('button',{name:'登记实播场次',exact:true}).click()
  await choose(page,'project_room_id',room.object_context.room_code)
  await form.locator('#business-business_date').fill('2027-01-13')
  await form.locator('#business-actual_start_at').fill(start)
  await form.locator('#business-actual_end_at').fill(end)
  await save(page)
  const live=page.getByRole('row').filter({hasText:'2027-01-13'})
  await live.getByRole('button',{name:'确认',exact:true}).click()
  await save(page)
  await page.goto('/pm/live-intervals')
  await page.getByRole('button',{name:'登记区间读数',exact:true}).click()
  await choose(page,'session_id','2027-01-13 12:00:00')
  await form.getByText('用累计读数算差额',{exact:true}).click()
  await form.locator('#business-interval_start_at').fill(start)
  await form.locator('#business-interval_end_at').fill(end)
  await form.getByLabel('累计序列',{exact:true}).fill('平台直播报表甲')
  await form.getByLabel('累计起点（北京时间）',{exact:true}).fill('2027-01-13T00:00:00')
  await form.getByLabel('成交金额期初（元）',{exact:true}).fill('10000')
  await form.getByLabel('成交金额期末（元）',{exact:true}).fill('22345.60')
  await form.getByLabel('投放金额期初（元）',{exact:true}).fill('380')
  await form.getByLabel('投放金额期末（元）',{exact:true}).fill('480')
  await form.locator('#business-source_reference').fill('EDGE-累计原单')
  await save(page)
  const original=page.getByRole('row').filter({hasText:'EDGE-累计原单'})
  await expect(original).toContainText('12345.6')
  await original.getByRole('button',{name:'确认',exact:true}).click()
  await save(page)
  await original.getByRole('button',{name:'查看详情',exact:true}).click()
  const details=page.locator('.ant-drawer:visible')
  await expect(details.getByRole('heading',{name:'累计读数依据'})).toBeVisible()
  await expect(details).toContainText('10000.00 → 22345.60')
  await details.locator('.ant-drawer-close').click()
  await original.getByRole('button',{name:'更正区间读数',exact:true}).click()
  await expect(form.getByLabel('成交金额期末（元）')).toHaveValue('22345.600000')
  await form.getByLabel('成交金额期末（元）').fill('22500')
  await form.locator('#business-source_reference').fill('EDGE-累计回执')
  await form.locator('#business-correction_reason').fill('平台重发期末成交')
  await save(page)
  const revision=page.getByRole('row').filter({hasText:'EDGE-累计回执'})
  await expect(revision).toContainText('12500')
  await revision.getByRole('button',{name:'确认',exact:true}).click()
  await save(page)
  await expect(revision).toContainText('已确认')
})
