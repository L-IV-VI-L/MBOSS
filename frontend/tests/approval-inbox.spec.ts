/** 用五个独立登录会话，在真实工作台核对当前岗位、两轮签审及退回原因。 */
import { expect, test, type Browser, type Page } from '@playwright/test'

const ledger = '/finance/reimbursements'
const filtered = ledger + '?pending_approval=1'
const voucher = 'FIN11-APPROVE'
const reason = '请核实差旅凭据后重新提交'
const link = (page:Page) => page.getByRole('link',{name:/^报销待办\s*\d+$/})
const rowFor = (page:Page, number:string) => page.getByRole('row')
  .filter({has:page.getByRole('cell',{name:number,exact:true})})

async function login(browser:Browser, role:string, controlClock=false) {
  const page = await browser.newPage({baseURL:process.env.MBOSS_FRONTEND_URL,
    ignoreHTTPSErrors:process.env.MBOSS_DEPLOYMENT_CHECK==='1',
    viewport:role==='dept' ? {width:390,height:844} : {width:1440,height:900}})
  if (controlClock) await page.clock.install()
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_fin11_'+role)
  await page.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_FIN11_'+role.toUpperCase()+'_PASSWORD']!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.locator('#main-content')).toBeVisible()
  return page
}

async function openInbox(page:Page) {
  // 各岗位从自己的工作台进入。跨账号的审批结果从服务端重新读取。
  await page.goto('/')
  await expect(link(page)).toHaveAccessibleName('报销待办 1')
  await link(page).click()
  await expect(page).toHaveURL(url=>url.pathname===ledger && url.searchParams.get('pending_approval')==='1')
  await expect(page.getByRole('heading',{name:'待我审批 1'})).toBeVisible()
  await expect(rowFor(page,voucher)).toBeVisible()
  await expect(rowFor(page,'FIN11-DRAFT')).toHaveCount(0)
}

async function act(page:Page, label:string, note?:string) {
  const row = rowFor(page,voucher)
  const direct = row.getByRole('button',{name:label,exact:true})
  const more = row.getByRole('button',{name:/^(更多)?操作$/})
  await expect(direct.or(more).first()).toBeVisible()
  if (await direct.count()) await direct.click()
  else {
    await more.click()
    await page.getByRole('menuitem',{name:label,exact:true}).click()
  }
  const form = page.getByRole('dialog',{name:label,exact:true})
  if (note) await form.locator('#business-correction_reason').fill(note)
  await form.getByRole('button',{name:'提交',exact:true}).click()
  await expect(form).toBeHidden()
}

async function completeTask(page:Page, label:string, note?:string) {
  await act(page,label,note)
  // 当前页立即移除办过的单；顶栏、筛选列表和实际签审动作一致。
  await expect(page.getByRole('heading',{name:'待我审批 0'})).toBeVisible()
  await expect(rowFor(page,voucher)).toHaveCount(0)
  await expect(link(page)).toHaveCount(0)
}

test('报销待办随两轮四级审批交接，退回后重提从部门经理开始',async ({browser})=>{
  test.setTimeout(120_000)
  const pages:Page[] = []
  try {
    for (const role of ['applicant','dept','lead','finance','general']) pages.push(await login(browser,role))
    const [applicant,dept,lead,finance,general] = pages
    await applicant.goto(ledger)
    await act(applicant,'提交审批')
    await expect(rowFor(applicant,voucher)).toContainText('待部门经理审批')
    await expect(link(applicant)).toHaveCount(0)
    // 分管领导能读该部门的单据，但第一步尚未轮到其审批。
    await lead.goto(filtered)
    await expect(lead.getByRole('heading',{name:'待我审批 0'})).toBeVisible()
    await expect(rowFor(lead,voucher)).toHaveCount(0)
    await expect(link(lead)).toHaveCount(0)

    await openInbox(dept)
    expect(await dept.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1)).toBe(true)
    await dept.goBack()
    await expect(dept).not.toHaveURL(/pending_approval=1/)
    await link(dept).click()
    await completeTask(dept,'部门经理审批')
    await openInbox(lead)
    await completeTask(lead,'退回修改',reason)

    await applicant.reload()
    await expect(rowFor(applicant,voucher)).toContainText('已退回')
    await act(applicant,'提交审批')
    await expect(rowFor(applicant,voucher)).toContainText('待部门经理审批')
    for (const [page,label] of [[dept,'部门经理审批'],[lead,'分管领导审批'],
                               [finance,'财务审批'],[general,'总经理审批']] as const) {
      await openInbox(page)
      await completeTask(page,label)
    }
    await general.getByRole('link',{name:'全部报销',exact:true}).click()
    const final = rowFor(general,voucher)
    await expect(final).toContainText('审批通过')
    await expect(rowFor(general,'FIN11-DRAFT')).toBeVisible()
    const id = await final.getAttribute('data-row-key')
    expect(id).toMatch(/^\d+$/)
    const response = await general.request.get('/api/finance/reimbursements/'+id+'/')
    expect(response.status()).toBe(200)
    const detail = await response.json()
    expect(detail.approval_round).toBe(2)
    expect(detail.approval_history.map((line:{approval_round:number; action:string})=>[line.approval_round,line.action])).toEqual([
      [1,'提交审批'],[1,'部门经理审批'],[1,'退回修改'],[2,'提交审批'],
      [2,'部门经理审批'],[2,'分管领导审批'],[2,'财务审批'],[2,'总经理审批'],
    ])
    expect(detail.approval_history[2].correction_reason).toBe(reason)
  } finally {
    await Promise.all(pages.map(page=>page.context().close()))
  }
})

test('待办件数仍为一时，停留在列表的审批人能看到新转入的单据',async ({browser})=>{
  const applicant = await login(browser,'applicant')
  const reviewer = await login(browser,'dept',true)
  try {
    const base = '/api/finance/reimbursements/'
    const csrf = await (await applicant.request.get('/api/core/auth/csrf/')).json()
    const headers = {'X-CSRFToken':csrf.csrf_token, Origin:new URL(applicant.url()).origin}
    const documents = await (await applicant.request.get(base)).json()

    async function post(number:string, command:'submit'|'withdraw') {
      const doc = documents.results.find((row:{voucher_no:string})=>row.voucher_no===number)
      expect(doc,number).toBeDefined()
      const path = base+doc.id+'/'
      const detail = await (await applicant.request.get(path)).json()
      const data = {request_key:'edge-swap-'+number+'-'+command, action_version:detail.action_version,
        ...(command==='withdraw' ? {correction_reason:'撤回演练草稿'} : {})}
      expect((await applicant.request.post(path+command+'/',{headers,data})).status()).toBe(204)
    }

    await post('FIN11-DRAFT','submit')
    await reviewer.goto(filtered)
    await expect(link(reviewer)).toHaveAccessibleName('报销待办 1')
    await expect(rowFor(reviewer,'FIN11-DRAFT')).toBeVisible()
    await expect(rowFor(reviewer,'FIN11-SWAP')).toHaveCount(0)
    // 两笔变动都发生在同一次轮询之前，仅控制审批人页面的定时器。
    const pause = await reviewer.evaluate(()=>new Date(Date.now()+500))
    await reviewer.clock.pauseAt(pause)
    await post('FIN11-DRAFT','withdraw')
    await post('FIN11-SWAP','submit')
    await expect(rowFor(reviewer,'FIN11-DRAFT')).toBeVisible()
    const summary = reviewer.waitForResponse(r=>r.url().endsWith(base+'pending-approval-count/') && r.status()===200)
    await reviewer.clock.fastForward(30_001)
    expect(await (await summary).json()).toEqual({count:1})
    await reviewer.clock.resume()
    await expect(rowFor(reviewer,'FIN11-SWAP')).toBeVisible()
    await expect(rowFor(reviewer,'FIN11-DRAFT')).toHaveCount(0)
    await expect(reviewer.getByRole('heading',{name:'待我审批 1'})).toBeVisible()
    await post('FIN11-SWAP','withdraw')
  } finally {
    await Promise.all([reviewer.context().close(),applicant.context().close()])
  }
})
