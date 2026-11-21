/** 以合成审批单验证实际付款工作台，初始化使用真实同源接口。 */
import { expect, test } from '@playwright/test'

test('财务按终审原行登记付款，详情能查回凭据和项目费用', async ({page}) => {
  test.setTimeout(60_000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  const finance=nav.getByRole('button',{name:'财务管理',exact:true})
  if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
  await nav.getByRole('link',{name:'费用报销',exact:true}).click()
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
    lines:[{category_code:'MANAGEMENT',subcategory_code:'TRAVEL',project_id:project.id,amount:'42.16'}]})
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
  if(await direct.count()) await direct.click()
  else {
    await row.getByRole('button',{name:/^(更多)?操作$/}).click()
    await page.getByRole('menuitem',{name:'登记实际付款',exact:true}).click()
  }
  const form=page.getByRole('dialog',{name:'登记实际付款'})
  await form.locator('#business-approved_line_no').fill('1')
  await form.locator('#business-paid_on').fill(today)
  await form.locator('#business-payment_reference').fill('EDGE-BANK-42')
  await form.locator('#business-paid_amount').fill('42.16')
  await form.locator('#business-expense_category_code').click()
  await page.getByTitle('差旅',{exact:true}).click()
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(form).toBeHidden()
  await row.getByRole('button',{name:'查看详情',exact:true}).click()
  const drawer=page.locator('.ant-drawer')
  await expect(drawer.getByRole('heading',{name:'实际付款与成本归属'})).toBeVisible()
  const payment=drawer.getByRole('row').filter({hasText:'EDGE-BANK-42'})
  await expect(payment).toContainText('42.16')
  await expect(payment).toContainText('直接项目')
})
