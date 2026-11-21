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

test('结算收入按业务月出现在财务对账页',async ({page})=>{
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
  await form.locator('#business-correction_reason').fill('客户撤回实际结款数字，确认收入仍按原单')
  await save(page)
  // 清空是一次有依据的更正。原版仍保存 1,300.75，草稿不应把清空误记为零或沿用旧值。
  const incomeRows = await page.request.get('/api/finance/income/?period_month=2027-01')
  expect(incomeRows.ok()).toBeTruthy()
  const versions = (await incomeRows.json()).results.filter((r:{settlement_no:string}) => r.settlement_no === 'EDGE-SET-JAN')
  expect(versions.map((r:{settlement_amount:string|null}) => r.settlement_amount)).toEqual([null, '1300.75'])
  await page.goto('/finance/reconciliation')
  await page.getByLabel('所属月份').fill('2027-01')
  const project = page.getByRole('row').filter({hasText:'联验应收项目'})
  await expect(project).toContainText('1234.56')
  await project.getByRole('button',{name:'查看详情'}).click()
  await expect(page.locator('.ant-drawer')).toContainText('2027-01')
  await expect(page.locator('.ant-drawer')).toContainText('1234.56')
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
  async function create(route:string,label:string,selects:Record<string,RegExp>,fields:Record<string,string>, marker:string) {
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
  await create('live-sessions','登记实播场次',{project_room_id:new RegExp('绑定 #'+room.id+'$')},
    {business_date:'2027-01-12',actual_start_at:start,actual_end_at:end},'2027-01-12')
  const session=(await records('live-sessions')).find(r=>r.business_date==='2027-01-12')!
  await create('participants','登记参与段',{session_id:new RegExp('^#'+session.id+' ·'),member_id:new RegExp('成员 #'+member.id+'$')},
    {joined_at:start,left_at:end,performance_share:'1'},'2027-01-12')
  const participant=(await records('participants')).find(r=>r.session_id===session.id)!
  await create('live-intervals','登记区间读数',{session_id:new RegExp('^#'+session.id+' ·')},
    {interval_start_at:start,interval_end_at:end,gmv:'6000',ad_spend:'2000',source_reference:'EDGE-INTERVAL-JAN'},'EDGE-INTERVAL-JAN')
  const metric=(await records('live-intervals')).find(r=>r.session_id===session.id)!
  await create('attributions','登记个人归因',{participant_id:new RegExp('^#'+participant.id+' ·'),session_metric_id:new RegExp('^#'+metric.id+' ·')},
    {personal_gsv:'6000',personal_ad_spend:'2000',source_reference:'EDGE-PERSON-JAN'},'EDGE-PERSON-JAN')
})
