/** 只有 HR 方案菜单的普通账号，创建两份同名方案，用项目备选原单核对选中的那一份。 */
import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function openLibrary(page: Page) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('browser_scheme_link')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_SCHEME_LINK_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  await nav.getByRole('button',{name:'人力资源',exact:true}).click()
  await openWorkflowEntry(nav, '绩效方案')
  await page.getByRole('tab',{name:'通用方案库',exact:true}).click()
}

test('HR 用同一笔业绩比较全额选档和超额累进，切换规则后重新试算', async ({page}) => {
  await openLibrary(page)
  await page.getByRole('button',{name:'员工备选方案',exact:true}).click()
  const form = page.getByRole('dialog',{name:'新建员工备选方案'})
  const kind = form.getByLabel('佣金分配规则')
  const sample = form.getByLabel('样例GSV（元）')
  const result = form.locator('output')
  await kind.selectOption('WHOLE')
  await form.getByLabel('累计上限（元）').fill('200000')
  await form.getByLabel('本档比例（%）').nth(0).fill('0.4')
  await form.getByLabel('本档比例（%）').nth(1).fill('1.2')
  await sample.fill('250000')
  await form.getByRole('button',{name:'试算金额'}).click()
  await expect(result).toHaveText('3,000.00 元')
  await kind.selectOption('PROGRESSIVE')
  await expect(result).toHaveCount(0)
  await sample.fill('250000')
  await form.getByRole('button',{name:'试算金额'}).click()
  await expect(result).toHaveText('1,400.00 元')
})

test('HR 保存后直接选择项目，取消关联保留方案，同名方案绑定准确', async ({page}) => {
  await openLibrary(page)
  const title='联验同名个人绩效'
  const create=page.getByRole('dialog',{name:'新建员工备选方案',exact:true})
  const binding=page.getByRole('dialog',{name:'关联项目 · '+title,exact:true})
  async function save(rate:string) {
    await page.getByRole('button',{name:'员工备选方案',exact:true}).click()
    await create.getByLabel('方案名称').fill(title)
    await create.getByLabel('第 1 名佣金比例').fill(rate)
    const receipt=page.waitForResponse(r=>r.url().endsWith('/api/hr/performance-schemes/') && r.request().method()==='POST')
    await create.getByLabel('保存后选择项目').check()
    await create.getByRole('button',{name:'保存方案',exact:true}).click()
    const location=await (await receipt).headerValue('Location')
    expect(location).toMatch(/^\/api\/hr\/performance-schemes\/\d+\/$/)
    await expect(binding.getByLabel('项目',{exact:true})).toBeEnabled()
    await expect(binding).toContainText('第 1 名 '+Number(rate).toFixed(2)+'%')
    return Number(location!.split('/').at(-2))
  }
  async function links(project:string) {
    return (await page.request.get('/api/hr/scheme-bindings/'+project+'/')).json()
  }
  const first=await save('1')
  const target=binding.getByLabel('项目',{exact:true})
  await target.selectOption({label:'测试品牌 1'})
  const project=await target.inputValue()
  await expect(binding.getByRole('button',{name:'保存关联'})).toBeEnabled()
  await binding.getByRole('button',{name:/Close|关闭/}).click()
  await expect(page.getByRole('heading',{name:title,exact:true})).toHaveCount(1)
  expect((await links(project)).options.some((o:{scheme_id:number})=>o.scheme_id===first)).toBe(false)

  await page.setViewportSize({width:390,height:844})
  const second=await save('2.5')
  expect(second).not.toBe(first)
  await target.selectOption({label:'测试品牌 1'})
  await expect(binding.getByLabel('关联范围')).toHaveValue('PROJECT')
  await binding.getByRole('button',{name:'保存关联'}).click()
  await expect(binding.locator('.assigned')).toContainText(title)
  await expect(binding.locator('.assigned')).toContainText('暂无个人绑定')
  const stored=await links(project)
  expect(stored.options.filter((o:{scheme_id:number})=>[first,second].includes(o.scheme_id)).map((o:{scheme_id:number})=>o.scheme_id)).toEqual([second])
  expect(stored.choices).toEqual([])
  expect(await binding.evaluate(el=>el.scrollWidth <= el.clientWidth + 1)).toBe(true)
  await binding.getByRole('button',{name:/Close|关闭/}).click()
  // 两份同名方案分别回查，以保存回执里的编号定位方案卡片。
  for(const id of [first,second]) {
    const card=page.locator('article').filter({hasText:'方案编号 '+id+' ·'}).filter({hasText:title})
    const direct=card.getByRole('button',{name:'查看已关联项目'})
    if(await direct.isVisible()) await direct.click()
    else {
      await card.getByRole('button',{name:'更多',exact:true}).click()
      await page.getByRole('menuitem',{name:'查看已关联项目'}).click()
    }
    const review=page.getByRole('dialog',{name:'已关联项目 · '+title})
    await expect(review).toContainText('方案 #'+id)
    if(id===first) await expect(review).toContainText('当前可见范围内没有已关联项目')
    else {
      await expect(review.getByRole('listitem')).toHaveCount(1)
      await expect(review.getByRole('listitem')).toContainText('测试品牌 1')
      await expect(review).toContainText('可见项目 1 个')
    }
    expect(await review.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true)
    await review.getByRole('button',{name:'关闭',exact:true}).last().click()
  }
})
