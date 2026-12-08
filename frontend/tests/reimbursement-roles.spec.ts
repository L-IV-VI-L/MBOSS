/** 七个独立岗位账号从工作台申请报销，提交后复核每行科目、备注和审批快照。 */
import { expect, test, type Locator } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

type Account = {username:string; password:string; number:string}
const roles = ['项目经理','运营','部门经理','人力资源经理','行政','副总经理','总经理','只读'] as const
const scenarios = roles.flatMap(title => (title === '只读' ? [false] : [false,true]).map(proxy=>({title,proxy})))

async function choose(form:Locator, selector:string, label:string) {
  const input = form.locator(selector)
  await expect(input).toBeEnabled()
  await input.click()
  if (selector === '#business-applicant_id') await input.fill(label)
  await form.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:label}).first().click()
}

for (const {title,proxy} of scenarios) {
  const task = title === '只读' ? '无报销申请权限' : proxy ? '代本部门员工申请报销' : '申请本人的报销'
  test(title+'从首页核对'+task, async ({browser},info) => {
    test.setTimeout(55000)
    const accounts:Record<string,Account> = JSON.parse(process.env.MBOSS_E2E_REIM_ROLES!)
    const account = accounts[title]
    const phone = title === '部门经理' && proxy
    const context = await browser.newContext({baseURL:info.project.use.baseURL, isMobile:phone, hasTouch:phone,
      viewport:phone ? {width:390,height:844} : {width:1440,height:960}})
    try {
      const page = await context.newPage()
      await page.goto('/login')
      await page.getByLabel('登录名',{exact:true}).fill(account.username)
      await page.getByLabel('密码',{exact:true}).fill(account.password)
      await page.getByRole('button',{name:'登录',exact:true}).click()
      if (phone) await page.getByRole('button',{name:'打开导航'}).click()
      const nav = page.getByRole('navigation',{name:'主导航'})
      const finance = nav.getByRole('button',{name:'财务管理',exact:true})
      if (await finance.getAttribute('aria-expanded') === 'false') await finance.click()
      await openWorkflowEntry(nav, '费用报销')
      const entry = page.getByRole('button',{name:'填写报销单',exact:true})
      const outside = process.env.MBOSS_E2E_REIM_OUTSIDE!
      const outsideOptions = await page.request.get('/api/finance/reimbursements/applicants/', {
        params:{department_id:outside,reimbursement_date:'2026-11-20'}})
      expect(outsideOptions.status()).toBe(403)
      if (title === '只读') {
        await expect(page.getByRole('heading',{name:'费用报销',exact:true}).first()).toBeVisible()
        await expect(entry).toHaveCount(0)
        await expect(page.getByRole('button',{name:'提交审批',exact:true})).toHaveCount(0)
        return
      }
      await entry.click()
      const form = page.getByRole('dialog')
      const colleague = title === '运营' ? accounts['行政'] : accounts['运营']
      const applicant = proxy ? colleague : account
      const voucher = account.number+(proxy ? '-DEPT' : '-SELF')
      const reason = title+(proxy ? '代填' : '本人')+'样品退运费用'
      await form.locator('#business-reimbursement_date').fill('2026-11-20')
      await choose(form,'#business-department_id',process.env.MBOSS_E2E_REIM_DEPT!)
      await choose(form,'#business-applicant_id',applicant.number)
      await form.locator('#business-company_name').fill('报销授权验收主体')
      await form.locator('#business-voucher_no').fill(voucher)
      await form.locator('#business-attachment_count').fill('0')
      await choose(form,'input[id$="-category_code"]','管理费用')
      await choose(form,'input[id$="-subcategory_code"]','其他费用')
      await form.locator('input[id$="-amount"]').fill('23.60')
      const submit = form.getByRole('button',{name:'提交',exact:true})
      if (phone) {
        await submit.click()
        await expect(form.getByRole('alert')).toContainText('第 1 行的其他费用备注')
      }
      await form.getByLabel('其他费用备注',{exact:true}).fill(reason)
      await submit.click()
      await expect(form).toBeHidden()
      const row = page.getByRole('row').filter({has:page.getByRole('cell',{name:voucher,exact:true})})
      await expect(row).toContainText('23.60')
      const direct = row.getByRole('button',{name:'提交审批',exact:true})
      const more = row.getByRole('button',{name:/^(更多)?操作$/})
      await expect(direct.or(more).first()).toBeVisible()
      if (await direct.count()) await direct.click()
      else {
        await more.click()
        await page.getByRole('menuitem',{name:'提交审批',exact:true}).click()
      }
      await page.getByRole('dialog',{name:'提交审批'}).getByRole('button',{name:'提交',exact:true}).click()
      await expect(row).toContainText('待部门经理审批')
      const id = await row.getAttribute('data-row-key')
      const detail = await page.request.get('/api/finance/reimbursements/'+id+'/')
      expect(detail.ok()).toBeTruthy()
      const body = await detail.json()
      expect(body.approval_round).toBe(1)
      expect(body.lines[0]).toMatchObject({subcategory_code:'OTHER',remark:reason})
      expect(body.approval_history[0].snapshot.lines[0].remark).toBe(reason)
      if (phone) {
        await row.getByRole('button',{name:'查看详情',exact:true}).click()
        const drawer = page.locator('.ant-drawer-content:visible')
        const line = drawer.getByRole('article',{name:'费用明细 1'})
        await expect(line.getByText(reason,{exact:true})).toBeInViewport()
        await expect(line.getByText('23.60',{exact:true})).toBeInViewport()
        await line.getByText('查看本行其他明细').click()
        await expect(line.getByText('发票张数',{exact:true})).toBeVisible()
        await line.getByText('查看本行其他明细').click()
        expect(await drawer.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true)
        await expect(page.locator('.ant-message-notice')).toHaveCount(0)
        await drawer.screenshot({path:info.outputPath('department-manager-reimbursement.png'),animations:'disabled'})
      }
    } finally {
      await context.close()
    }
  })
}
