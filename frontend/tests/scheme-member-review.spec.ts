/** HR 从方案库绑定两名同名成员，只有项目菜单的经办人从项目里改选其中一人。 */
import { expect, test, type Page } from '@playwright/test'

test('两个入口以方案号和人员编号核对同名方案与同名成员',async({page,browser},info)=>{
  async function login(tab:Page,who:'hr'|'pm'){
    await tab.goto('/login')
    await tab.getByLabel('登录名',{exact:true}).fill('browser_bind_'+who)
    await tab.getByLabel('密码',{exact:true}).fill(process.env['MBOSS_E2E_BIND_'+who.toUpperCase()+'_PASSWORD']!)
    await tab.getByRole('button',{name:'登录',exact:true}).click()
    await expect(tab.getByRole('navigation',{name:'主导航'})).toBeVisible()
  }
  const title='同名联验佣金', brand='绩效绑定联验品牌'
  await login(page,'hr')
  await page.getByRole('button',{name:'人力资源',exact:true}).click()
  await page.getByRole('link',{name:'绩效方案',exact:true}).click()
  async function create(rate:string,bind:boolean){
    await page.getByRole('button',{name:'创建绩效方案'}).click()
    const modal=page.getByRole('dialog',{name:'创建绩效方案'})
    await modal.getByLabel('方案名称').fill(title)
    await modal.getByLabel('第 1 名佣金比例').fill(rate)
    const receipt=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/performance-schemes/'))
    await modal.getByRole('button',{name:bind?'保存并选择项目':'保存方案',exact:true}).click()
    const location=await (await receipt).headerValue('Location')
    expect(location).toMatch(/\/\d+\/$/)
    return location!.split('/').at(-2)!
  }
  const other=await create('2.5',false)
  const first=await create('1',true)
  const dialog=page.getByRole('dialog',{name:'关联项目 · '+title})
  await dialog.getByLabel('项目',{exact:true}).selectOption({label:brand})
  await dialog.getByRole('button',{name:'保存关联'}).click()
  await expect(dialog.locator('.assigned')).toContainText('暂无个人绑定')
  await dialog.getByLabel('关联范围').selectOption('ALL')
  const recipients=dialog.getByRole('region',{name:'全员绑定名单'})
  await expect(recipients.getByRole('listitem')).toHaveCount(2)
  const names=await recipients.getByRole('listitem').allTextContents()
  expect(names.every(n=>/^同名联验 · 工号 BIND-[AB] · 员工 #\d+$/.test(n))).toBe(true)
  expect(names[0]).not.toBe(names[1])
  await expect(page.locator('.ant-message-notice')).toHaveCount(0,{timeout:10000})
  await dialog.screenshot({path:info.outputPath('hr-review-team.png')})
  const pm=await browser.newContext({baseURL:info.project.use.baseURL})
  try {
    const tab=await pm.newPage()
    await login(tab,'pm')
    // 项目经办从另一会话新增成员；HR 当前看到的两人不能提交成三人的绑定。
    const csrf=await (await tab.request.get('/api/core/auth/csrf/')).json()
    const added=await tab.request.post('/api/pm/members/',{headers:{'X-CSRFToken':csrf.csrf_token},
      data:{project_id:Number(await dialog.getByLabel('项目',{exact:true}).inputValue()),
        employee_id:Number(process.env.MBOSS_E2E_BIND_JOINER),role_code:'MANAGER',valid_from:process.env.MBOSS_E2E_BIND_DAY}})
    expect(added.status()).toBe(204)
    await dialog.getByRole('button',{name:'保存关联'}).click()
    await expect(dialog.getByRole('alert')).toContainText('项目人员名单已变化')
    await dialog.getByRole('button',{name:'重新读取'}).click()
    await expect(recipients.getByRole('listitem')).toHaveCount(3)
    await expect(recipients).toContainText('新到岗联验')
    await expect(dialog.locator('.assigned')).toContainText('暂无个人绑定')
    await dialog.getByRole('button',{name:'保存关联'}).click()
    await expect(dialog.locator('.assigned dd')).toHaveText(Array(3).fill(title+' · #'+first))
    const nav=tab.getByRole('navigation',{name:'主导航'})
    await expect(nav.getByRole('button',{name:'人力资源',exact:true})).toHaveCount(0)
    await nav.getByRole('button',{name:'项目管理',exact:true}).click()
    await nav.getByRole('link',{name:'项目档案',exact:true}).click()
    const row=tab.getByRole('row').filter({hasText:brand})
    await row.getByRole('button',{name:'绩效方案',exact:true}).click()
    const drawer=tab.locator('.ant-drawer-content:visible')
    await tab.setViewportSize({width:390,height:844})
    const scheme=drawer.getByRole('combobox',{name:'绩效方案',exact:true})
    await scheme.selectOption({label:title+' · #'+other})
    await expect(drawer.locator('.rule')).toContainText('方案 #'+other+' · GSV · 第 1 名 2.5%')
    await drawer.getByLabel('关联范围').selectOption('PERSON')
    await drawer.getByRole('combobox',{name:'项目人员',exact:true}).selectOption({label:names[1]})
    await expect(drawer).toContainText('当前个人方案为「'+title+' · #'+first+'」')
    await expect(drawer.getByRole('button',{name:'保存关联'})).toBeEnabled()
    await tab.screenshot({path:info.outputPath('project-person-mobile.png')})
    expect(await drawer.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true)
    await drawer.getByRole('button',{name:'保存关联'}).click()
    await expect(drawer.getByText(names[1],{exact:true}).and(drawer.locator('dt')).locator('+ dd')).toHaveText(title+' · #'+other)
    await expect(drawer.getByText(names[0],{exact:true}).and(drawer.locator('dt')).locator('+ dd')).toHaveText(title+' · #'+first)
    await drawer.getByRole('tab',{name:'项目人员',exact:true}).click()
    for (const [index, id] of [first, other].entries()) {
      const member=drawer.getByRole('listitem').filter({hasText:names[index].split(' · ').slice(1).join(' · ')})
      await expect(member).toContainText('本项目当前个人方案 · '+title+' · #'+id)
    }
    await expect(drawer.getByText('本项目当前个人方案 · '+title+' · #'+first,{exact:true})).toHaveCount(2)
    await expect(drawer.getByText('本项目当前个人方案 · '+title+' · #'+other,{exact:true})).toBeVisible()
  } finally {await pm.close()}
})
