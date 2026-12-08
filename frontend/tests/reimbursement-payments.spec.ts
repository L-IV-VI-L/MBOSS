/** 以合成审批单验证实际付款工作台，初始化使用真实同源接口。 */
import { expect, test } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

test('财务按终审原行登记付款，详情能查回凭据和项目费用', async ({page}) => {
  test.setTimeout(120_000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const finance=nav.getByRole('button',{name:'财务管理',exact:true})
  if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
  await openWorkflowEntry(nav, '费用报销')
  const csrf=await (await page.request.get('/api/core/auth/csrf/')).json()
  const headers={'X-CSRFToken':csrf.csrf_token, Origin:new URL(page.url()).origin}
  const post=async(path:string,data:Record<string,unknown>)=>{
    const response=await page.request.post(path,{headers,data})
    expect(response.status()).toBe(204)
  }
  const employee=(await (await page.request.get('/api/hr/employees/')).json()).results[0]
  const projects=(await (await page.request.get('/api/pm/projects/')).json()).results
  const project=projects.find((item:{project_code:string})=>item.project_code==='EDGE-P')
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  const base='/api/finance/reimbursements/', voucher='EDGE-REIM-PAY'
  await post(base,{company_name:'合成公司',department_id:employee.department_id,applicant_id:employee.employee_id,
    reimbursement_date:today,voucher_no:voucher,attachment_count:0,request_key:'edge-exp-pay',
    lines:[{category_code:'MANAGEMENT',subcategory_code:'TRAVEL',description:'城际车票',project_id:project.id,amount:'42.16'},
      {category_code:'MANAGEMENT',subcategory_code:'OFFICE',description:'纸张',project_id:project.id,amount:'5.00'}]})
  const item=(await (await page.request.get(base)).json()).results.find((r:{voucher_no:string})=>r.voucher_no===voucher)
  const detail=base+item.id+'/'
  for(const action of ['submit','dept_approve','lead_approve','finance_approve','general_approve']){
    const current=await (await page.request.get(detail)).json()
    await post(detail+action+'/',{request_key:'edge-exp-pay-'+action,action_version:current.action_version})
  }
  await page.reload()
  const row=page.getByRole('row').filter({hasText:voucher})
  await expect(row).toContainText('审批通过')
  const direct=row.getByRole('button',{name:'登记实际付款',exact:true})
  const more=row.getByRole('button',{name:/^(更多)?操作$/})
  const openPayment = async () => {
    // 保存后名单会重新取数，须等操作列重新出现再区分桌面按钮与收起的菜单。
    await expect(direct.or(more).first()).toBeVisible()
    if(await direct.isVisible()) await direct.click()
    else {
      await more.click()
      await page.getByRole('menuitem',{name:'登记实际付款',exact:true}).click()
    }
  }
  const form=page.getByRole('dialog',{name:'登记实际付款'})
  const submit = form.getByRole('button',{name:'提交',exact:true})
  const choose = async (title:RegExp) => {
    const input = page.getByRole('combobox',{name:'终审报销明细'})
    await expect(input).toBeEnabled()
    await form.locator('.ant-select-selector').filter({has:input}).click()
    await page.getByTitle(title).click()
  }
  const pay = async (reference:string, amount:string) => {
    await form.locator('#business-paid_on').fill(today)
    await form.locator('#business-payment_reference').fill(reference)
    await form.locator('#business-paid_amount').fill(amount)
    await form.locator('#business-expense_category_code').click()
    await page.getByTitle('差旅',{exact:true}).click()
    await submit.click()
    await expect(form).toBeHidden()
  }
  await openPayment()
  await expect(submit).toBeDisabled()
  await choose(/第 1 行.*城际车票.*待付 42.16/)
  await expect(form.getByText('42.16 元',{exact:true})).toHaveCount(2)
  await form.locator('#business-paid_amount').fill('42.17')
  await expect(form.getByRole('alert')).toContainText('超过该行剩余待付金额')
  await expect(submit).toBeDisabled()
  await choose(/第 2 行.*纸张/)
  await expect(form.locator('#business-paid_amount')).toHaveValue('')
  await pay('EDGE-PAPER', '5.00')
  await openPayment()
  await choose(/第 1 行.*城际车票/)
  await pay('EDGE-BANK-1', '20.01')
  await openPayment()
  // 窄屏也可查余额和办理尾款，凭据登记后再回到桌面核对付款历史。
  await page.setViewportSize({width:390, height:844})
  await choose(/第 1 行.*待付 22.15/)
  await expect(form.getByText('20.01 元',{exact:true})).toBeVisible()
  await expect(form.getByText('22.15 元',{exact:true})).toBeVisible()
  expect(await form.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true)
  await pay('EDGE-BANK-42', '22.15')
  await page.setViewportSize({width:1440, height:1000})
  await openPayment()
  await expect(form.getByRole('status')).toContainText('所有终审明细均已付清')
  await expect(submit).toBeDisabled()
  await form.getByRole('button',{name:'取消',exact:true}).click()
  await row.getByRole('button',{name:'查看详情',exact:true}).click()
  const drawer=page.locator('.ant-drawer')
  await expect(drawer.getByRole('heading',{name:'实际付款与成本归属'})).toBeVisible()
  const payment=drawer.getByRole('row').filter({hasText:'EDGE-BANK-42'})
  await expect(payment).toContainText('22.15')
  await expect(payment).toContainText('直接项目')
})
