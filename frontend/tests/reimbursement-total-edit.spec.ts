/** 在真实的退回报销上增删行，核对回填、手机合计、保存结果及上轮快照。 */
import { expect, test } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

test('退回报销按当前明细重算，上一轮提交金额保留', async ({page}, info) => {
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_admin')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ADMIN_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav = page.getByRole('navigation',{name:'主导航'})
  const finance = nav.getByRole('button',{name:'财务管理',exact:true})
  if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
  await openWorkflowEntry(nav, '费用报销')
  const csrf = await (await page.request.get('/api/core/auth/csrf/')).json()
  const headers = {'X-CSRFToken':csrf.csrf_token, Origin:new URL(page.url()).origin}
  const base = '/api/finance/reimbursements/', voucher = 'FIN09-RETURNED-TOTAL'
  const person = (await (await page.request.get('/api/hr/employees/')).json()).results[0]
  const today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  const lines = ['0.10','0.20'].map(amount => ({category_code:'MANAGEMENT',subcategory_code:'OFFICE',amount}))
  const created = await page.request.post(base,{headers,data:{company_name:'样例主体',department_id:person.department_id,
    applicant_id:person.employee_id,reimbursement_date:today,voucher_no:voucher,attachment_count:0,lines,request_key:'total-edit-create'}})
  expect(created.status()).toBe(204)
  const item = (await (await page.request.get(base)).json()).results.find((r:{voucher_no:string}) => r.voucher_no===voucher)
  const path = base+item.id+'/'
  for (const action of ['submit','send_back']) {
    const current = await (await page.request.get(path)).json()
    const data = {action_version:current.action_version, request_key:'total-edit-'+action,
      ...(action==='send_back' ? {correction_reason:'核对费用明细'} : {})}
    expect((await page.request.post(path+action+'/',{headers,data})).status()).toBe(204)
  }
  await page.reload()
  const row = page.getByRole('row').filter({hasText:voucher})
  await expect(row).toContainText('已退回')
  const edit = row.getByRole('button',{name:'继续编辑',exact:true})
  if (await edit.isVisible()) await edit.click()
  else {
    await row.getByRole('button',{name:/^(更多)?操作$/}).click()
    await page.getByRole('menuitem',{name:'继续编辑',exact:true}).click()
  }
  const form = page.getByRole('dialog',{name:'继续编辑'})
  const summary = form.getByRole('status',{name:'报销金额核对'})
  await expect(summary).toContainText('0.30')
  await page.setViewportSize({width:390,height:844})
  const entries = form.locator('section[aria-label="费用明细"] > .line')
  await entries.first().getByRole('button',{name:'移除'}).click()
  await expect(summary).toContainText('0.20')
  await entries.first().locator('input[id$="-amount"]').fill('10001.01')
  await expect(summary).toContainText('10,001.01')
  await expect(summary).toContainText('壹万零壹元零壹分')
  await summary.scrollIntoViewIfNeeded()
  await expect(summary).toBeInViewport()
  expect(await form.evaluate(node=>node.scrollWidth <= node.clientWidth+1)).toBe(true)
  await form.screenshot({path:info.outputPath('returned-total-mobile.png')})
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(form).toBeHidden()
  const saved = await (await page.request.get(path)).json()
  expect(saved.total_amount).toBe('10001.01')
  expect(saved.lines).toHaveLength(1)
  const firstRound = saved.approval_history.find((entry:{action:string})=>entry.action==='提交审批')
  expect(firstRound.snapshot.total_amount).toBe('0.30')
})
