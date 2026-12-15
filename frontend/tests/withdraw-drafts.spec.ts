import { expect, test, type Page } from '@playwright/test'

// 数据由隔离联验库提供。用实际接口建立草稿，再从桌面列表核对用户可见的撤销、取消和重录。
async function login(page:Page, manual=false) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(manual?'manual_submitter':'browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(manual?process.env.MBOSS_E2E_MANUAL_SUBMIT!:process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
}
async function register(page:Page, path:string, data:Record<string,unknown>) {
  const token=await (await page.request.get('/api/core/auth/csrf/')).json()
  const response=await page.request.post('/api'+path+'/',{data,headers:{
    'X-CSRFToken':token.csrf_token,Origin:new URL(page.url()).origin,'Idempotency-Key':crypto.randomUUID(),
  }})
  expect(response.ok(),await response.text()).toBeTruthy()
  await page.goto(path)
}
async function withdraw(page:Page, identity:string, amount:string, bank=false) {
  const row=page.getByRole('row').filter({hasText:identity})
  const button=row.getByRole('button',{name:bank?'撤销流水':'撤销草稿',exact:true})
  const dialog=page.getByRole('dialog')
  if(bank){
    // 原生流水表的链接配色不能覆盖危险动作。
    const red=await button.evaluate(node=>{
      const [r,g,b]=getComputedStyle(node).color.match(/\d+/g)!.map(Number)
      return r>g && r>b
    })
    expect(red).toBeTruthy()
  }
  await button.click()
  await expect(dialog).toContainText(amount)
  if(identity==='QA-INC-VOID')await expect(dialog).toContainText('联验应收项目')
  await dialog.getByRole('button',{name:'取消'}).click()
  await expect(dialog).toBeHidden()
  await button.click()
  await dialog.getByLabel('撤销原因').fill('联验误录')
  await page.screenshot({path:test.info().outputPath('撤销确认.png'),animations:'disabled'})
  await dialog.getByRole('button',{name:'确认撤销'}).click()
  await expect(dialog).toBeHidden()
  if(bank) {
    await expect(row).toHaveCount(0)
    await page.getByLabel('认领状态').selectOption('void')
  }
  await expect(row).toContainText('已撤销')
  await expect(button).toHaveCount(0)
}

test('工资奖扣撤销草稿后保留原单行号',async({page})=>{
  await login(page)
  const path='/hr/wage-entries'
  const jobs=await (await page.request.get('/api'+path+'/assignments/?period_month=2026-11&page_size=100')).json()
  const job=jobs.results.find((item:{employee_no:string})=>item.employee_no==='WEBPAY')
  await register(page,path,{assignment_id:job.id,period_month:'2026-11-01',entry_kind:'REWARD',
    entry_amount:'35.15',reason:'原单重复',source_record_key:'QA-WAGE-VOID'})
  await withdraw(page,'QA-WAGE-VOID','35.15')
})

test('绩效登记人可撤销自己的未确认调整',async({page})=>{
  await login(page,true)
  const path='/hr/performance-adjustments'
  const items=await (await page.request.get('/api'+path+'/results/?business_month=2026-11')).json()
  await register(page,path,{result_id:items.results[0].result_id,amount:'10.25',reason:'绩效调整联验误录'})
  await withdraw(page,'绩效调整联验误录','10.25')
  const filters=page.getByRole('form',{name:'绩效调整筛选'})
  await filters.getByLabel('审批状态').selectOption('VOID')
  await filters.getByRole('button',{name:'查询'}).click()
  await expect(page.getByRole('row').filter({hasText:'绩效调整联验误录'})).toContainText('已撤销')
})

test('经营费用补录撤销草稿',async({page})=>{
  await login(page)
  await register(page,'/finance/manual-expenses',{entity_name:'联验公司',voucher_no:'QA-EXP-VOID',voucher_line:1,
    period_month:'2026-11-01',expense_subject:'HANDLING_FEE',amount:'120.35',bearer_code:'COMPANY',
    source_reference:'银行原单',request_key:crypto.randomUUID()})
  await withdraw(page,'QA-EXP-VOID','120.35')
})

test('结算收入台账撤销草稿',async({page})=>{
  await login(page)
  const projects=await (await page.request.get('/api/pm/projects/?page_size=100')).json()
  const project=projects.results.find((item:{project_code:string})=>item.project_code==='EDGE-P')
  await register(page,'/finance/income',{project_id:project.id,settlement_no:'QA-INC-VOID',
    business_period_month:'2026-11-01',settlement_period_month:'2026-11-01',settled_at:'2026-11-22T10:00:00+08:00',
    recognized_income_amount:'850.11',source_reference:'联验结算单',request_key:crypto.randomUUID()})
  await withdraw(page,'QA-INC-VOID','850.11')
})

test('撤销未认领流水后用同号登记正确金额',async({page})=>{
  await login(page)
  const path='/finance/bank-entries'
  const list=await (await page.request.get('/api'+path+'/')).json()
  const data={department_id:list.departments[0].id,account_ref:'QA-ACC',bank_reference:'QA-BANK-VOID',
    payer:'联验付款方',amount:'193.50',occurred_at:'2025-10-30T23:15:00+08:00'}
  await register(page,path,data)
  await withdraw(page,data.bank_reference,'193.50',true)
  const row=page.getByRole('row').filter({hasText:data.bank_reference})
  await expect(row.getByRole('button',{name:'办理认领'})).toHaveCount(0)
  await register(page,path,{...data,amount:'193.60'})
  await expect(row).toContainText('193.60')
  await expect(row).toContainText('待认领')
})
