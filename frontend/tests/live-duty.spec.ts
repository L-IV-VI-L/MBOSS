/** 从真实工作台首页办理一次交接；三位员工与复核人分别持有独立会话。 */
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test'

const day = process.env.MBOSS_DUTY_DAY!
const prefix = process.env.MBOSS_DUTY_PREFIX!
const accountKeys = ['host', 'first', 'next', 'review', 'manager'] as const
type Account = typeof accountKeys[number]
const duty = '/api/pm/self-gsv/duty/'

async function openAccount(browser: Browser, account: Account, mobile: boolean) {
  const context = await browser.newContext({
    baseURL: process.env.MBOSS_FRONTEND_URL,
    viewport: mobile ? {width: 390, height: 844} : {width: 1440, height: 1000},
    hasTouch: mobile,
    isMobile: mobile,
    timezoneId: 'Asia/Shanghai',
  })
  const page = await context.newPage()
  await page.goto('/login')
  await page.getByLabel('登录名', {exact:true}).fill(prefix + '_' + account)
  await page.getByLabel('密码', {exact:true}).fill(process.env['MBOSS_DUTY_' + account.toUpperCase() + '_PASSWORD']!)
  await page.getByRole('button', {name:'登录',exact:true}).click()
  await expect(page.getByRole('button', {name:'账号菜单'})).toBeVisible()
  return {context, page}
}

async function photo(page: Page, amount: string) {
  const base64 = await page.evaluate(value => {
    const canvas = document.createElement('canvas')
    canvas.width=720
    canvas.height=220
    const brush=canvas.getContext('2d')!
    brush.fillStyle='#edf2f8'
    brush.fillRect(0,0,canvas.width,canvas.height)
    brush.fillStyle='#121212'
    brush.font='24px Microsoft YaHei'
    brush.fillText('模拟直播 · 交接验收',25,44)
    brush.fillText('直播间用户支付金额（含异常交易）',25,100)
    brush.font='40px Arial'
    brush.fillText('¥'+value,25,167)
    return canvas.toDataURL('image/png').split(',')[1]
  }, amount)
  return {name:'模拟交接读数.png', mimeType:'image/png', buffer:Buffer.from(base64,'base64')}
}

type ReadingOptions = {peer?: string, retry?: boolean, original?: string}

async function enterAmount(page: Page, trigger: Locator, amount: string, clock: string, options: ReadingOptions = {}) {
  await trigger.click()
  const dialog=page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  if (options.peer) {
    const select=dialog.getByLabel('交接对象')
    const match=select.locator('option').filter({hasText:options.peer})
    await select.selectOption((await match.getAttribute('value'))!)
  }
  await dialog.getByLabel('实际时间').fill(day + 'T' + clock)
  await dialog.getByRole('radio',{name:'直播间用户支付金额（含异常交易）',exact:true}).check()
  await expect(dialog.getByRole('radio',{name:'直播间用户支付金额（含异常交易）',exact:true})).toBeVisible()
  await expect(dialog.getByRole('button', {name:'拍照',exact:true})).toBeVisible()
  await expect(dialog.locator('input[aria-label="拍照"]')).toHaveAttribute('capture','environment')
  await dialog.getByLabel('相册选图',{exact:true}).setInputFiles(await photo(page, options.original ?? amount))
  await dialog.getByLabel('累计金额（元）').fill(amount)
  if (options.retry) {
    await page.route('**'+duty+'readings/',route=>route.abort('failed'),{times:1})
    await dialog.getByRole('button',{name:'核对并保存'}).click()
    await expect(dialog.getByRole('alert')).toBeVisible()
    await expect(dialog.getByLabel('累计金额（元）')).toHaveValue(amount)
    await expect(dialog.getByAltText('后台截图预览')).toBeVisible()
  }
  const response=page.waitForResponse(r=>r.url().endsWith(duty+'readings/') && r.request().method()==='POST')
  await dialog.getByRole('button',{name:'核对并保存'}).click()
  expect((await response).status()).toBe(204)
  await expect(dialog).not.toBeVisible()
}

test('员工共享交接凭据，部门经理核对右栏 GSV 后本人可回查确认金额',async({browser}, info)=>{
  test.setTimeout(180000)
  const desktop=process.env.MBOSS_E2E_JOB_PRESETS==='1'
  const contexts:BrowserContext[]=[]
  const pages={} as Record<Account,Page>
  try {
    for(const account of accountKeys) {
      const {context,page}=await openAccount(browser,account,!desktop && (account==='first'||account==='next'))
      contexts.push(context)
      pages[account]=page
      if(account==='review') await page.goto('/pm/self-gsv')
      else if(account==='manager') await page.getByRole('link',{name:'确认个人 GSV',exact:true}).click()
      else {
        const shortcut=page.locator('a.duty-shortcut').filter({hasText:'场次登记'}).first()
        await expect(shortcut).toBeVisible()
        if(!desktop && account==='first') await page.screenshot({path:info.outputPath('390px-员工首页.png'),animations:'disabled'})
        if(account==='host') {
          await expect(page.getByRole('link',{name:'今日待播 2'})).toBeVisible()
          await expect(page.getByRole('link',{name:'全部待播 3'})).toBeVisible()
          await page.screenshot({path:info.outputPath('主播工作台.png'),animations:'disabled'})
          await page.getByRole('link',{name:'全部待播 3'}).click()
        } else {
          await expect(page.getByRole('link',{name:/今日待播|全部待播/})).toHaveCount(0)
          await shortcut.click()
          if(account==='first'||account==='next') {
            await page.locator('.registrations .record').first().waitFor()
            await page.locator('.ledger-links summary').click()
            await page.getByRole('button',{name:'交接与历史读数'}).click()
            await page.goto('/pm/self-gsv?view=readings')
          }
        }
        await expect(page).toHaveURL(/\/pm\/self-gsv/)
      }
    }
    const current=(page:Page)=>page.getByRole('region',{name:'当前班次'})
    const action=(page:Page,label:string)=>current(page).getByRole('button',{name:label,exact:true}).first()
    const {host,first,next}=pages
    // 同一主播当天两个班次，明天一个班次。跨日预览不提供提前登记。
    const queue=host.getByRole('region',{name:'我的待播班次'})
    const todayButton=queue.getByRole('button',{name:/今日待播/})
    const allButton=queue.getByRole('button',{name:/全部待播/})
    await expect(allButton).toHaveAttribute('aria-pressed','true')
    await expect(queue.getByRole('listitem')).toHaveCount(3)
    const tomorrow=queue.getByRole('listitem').filter({hasText:process.env.MBOSS_DUTY_TOMORROW!})
    await expect(tomorrow).toContainText('当日可登记')
    await expect(tomorrow.getByRole('button')).toHaveCount(0)
    await host.screenshot({path:info.outputPath('全部待播.png'),animations:'disabled'})
    await todayButton.click()
    await expect(queue.getByRole('listitem')).toHaveCount(2)
    await expect(tomorrow).toHaveCount(0)
    await host.screenshot({path:info.outputPath('今日待播.png'),animations:'disabled'})
    await queue.getByRole('listitem').filter({hasText:'B 班'}).getByRole('button',{name:'上播登记'}).click()
    await expect(host.getByRole('dialog')).toContainText('10:30 – 12:00')
    await host.getByRole('dialog').getByRole('button',{name:/取\s*消/}).click()
    await expect(host.getByRole('dialog')).not.toBeVisible()
    await expect(action(first,'接班登记')).toBeVisible()
    await expect(first.getByRole('region',{name:'我的待播班次'})).toHaveCount(0)
    if(!desktop) await first.screenshot({path:info.outputPath('390px-当前班次.png'),animations:'disabled'})
    // 主播排有 A、B 两班，在本人排班详情点入口，明确定位到 A 班。
    await host.goto('/pm/shifts')
    const shift=host.locator('tr[data-row-key="'+process.env.MBOSS_DUTY_A+'"]')
    await expect(shift).toBeVisible()
    const detail=shift.getByRole('button',{name:'查看班次详情',exact:true})
    if (await detail.isVisible()) await detail.click()
    else {
      await shift.getByRole('button',{name:/更多操作|^操作$/}).click()
      await host.getByRole('menuitem',{name:'查看班次详情',exact:true}).click()
    }
    await host.getByRole('link',{name:'登记本班业绩'}).click()
    await expect(host).toHaveURL(new RegExp('shift_id='+process.env.MBOSS_DUTY_A+'(?:&|$)'))
    await enterAmount(host,action(host,'上播登记'),'1000','09:00')
    await host.getByRole('link',{name:'查看本人班次'}).click()
    await expect(todayButton).toHaveAttribute('aria-pressed','true')
    await expect(todayButton).toContainText('1')
    await expect(allButton).toContainText('2')
    await expect(action(host,'下播登记')).toBeVisible()
    await expect(queue.getByRole('listitem')).toHaveCount(1)
    await expect(queue.getByRole('listitem')).toContainText('B 班')
    await enterAmount(first,action(first,'接班登记'),'1000','09:00',{retry:true})
    await enterAmount(first,action(first,'登记交接'),'1282','10:30',{peer:'场控小王',original:'1283'})
    async function openPendingFromHome() {
      await next.goto('/')
      const waiting=next.locator('a.duty-shortcut').filter({hasText:'场次登记'})
      await expect(waiting).toContainText('有交接读数待你核对')
      await waiting.click()
      await action(next,'核对交接').click()
    }
    await openPendingFromHome()
    const disagree=next.getByRole('dialog',{name:'核对交接'})
    await disagree.getByRole('button',{name:'有差异'}).click()
    await disagree.getByLabel('差异说明').fill('截图右栏为 1283 元')
    await disagree.getByRole('button',{name:'提交差异'}).click()
    await expect(disagree).not.toBeVisible()
    await first.reload()
    await first.getByRole('region',{name:'我的月度台账'}).getByRole('button',{name:'查看记录'}).click()
    await first.getByRole('dialog').getByRole('button',{name:'更正交班读数'}).click()
    const correction=first.getByRole('dialog',{name:'更正读数'})
    await correction.getByLabel('累计金额（元）').fill('1283')
    await correction.getByLabel('更正说明').fill('对照交接原图校正末位数')
    await expect(correction.getByAltText('后台截图预览')).toBeVisible()
    await correction.getByRole('button',{name:'核对并保存'}).click()
    await expect(correction).not.toBeVisible()
    await openPendingFromHome()
    const acknowledge=next.getByRole('dialog')
    await expect(acknowledge).toContainText(/1,?283/)
    await expect(acknowledge).toContainText('直播间用户支付金额')
    await expect(acknowledge).toContainText(/交接对象\s*场控小李/)
    await expect(acknowledge).toContainText(/登记人\s*场控小李/)
    await expect(acknowledge).toContainText('待我核对')
    await expect(acknowledge.getByAltText('接班凭据预览')).toBeVisible()
    expect(await acknowledge.evaluate(el=>el.getBoundingClientRect().width<=innerWidth)).toBe(true)
    if(!desktop) await next.screenshot({path:info.outputPath('390px-交接核对.png'),animations:'disabled'})
    const accepted=next.waitForResponse(r=>/\/readings\/\d+\/ack\/$/.test(r.url()) && r.request().method()==='POST')
    await acknowledge.getByRole('button',{name:'确认',exact:true}).click()
    expect((await accepted).status()).toBe(204)
    await expect(acknowledge).not.toBeVisible()
    await enterAmount(next,action(next,'交班登记'),'1600','12:00')
    await enterAmount(host,action(host,'下播登记'),'1600','12:00')
    for(const [page,delta] of [[host,600],[first,283],[next,317]] as const) {
      await page.reload()
      const monthly=page.getByRole('region',{name:'我的月度台账'})
      await expect(monthly).toContainText(String(delta))
      const response=await page.request.get(duty+'?month='+day.slice(0,7))
      expect(response.status()).toBe(200)
      expect((await response.json()).ledger.some((row:{delta:string|null})=>row.delta!==null && Number(row.delta)===delta)).toBe(true)
      const prior=await page.request.get('/api/pm/self-gsv/?mode=self&month='+day.slice(0,7))
      expect(Number((await prior.json()).confirmed_gsv)).toBe(0)
    }
    await pages.review.reload()
    const reviews=pages.review.getByRole('region',{name:'运营核准'})
    const reviewToggle=reviews.getByRole('button',{name:/运营核准/})
    await expect(reviewToggle).toBeVisible()
    if (await reviewToggle.getAttribute('aria-expanded')!=='true') await reviewToggle.click()
    const operatorRow=reviews.locator('.ledger-row').filter({hasText:'场控小李'})
    await operatorRow.getByRole('button',{name:'核准实际参与段'}).click()
    const reviewDialog=pages.review.getByRole('dialog',{name:'核准实际参与段'})
    await expect(reviewDialog.getByLabel('实际参与段')).toContainText('场控小李')
    await reviewDialog.getByRole('button',{name:'确认核准'}).click()
    await expect(operatorRow).toHaveCount(0)
    await first.reload()
    await expect(first.getByRole('region',{name:'我的月度台账'})).toContainText('待部门经理确认')
    await pages.manager.reload()
    const managerQueue=pages.manager.getByRole('region',{name:'部门经理确认'}), managerRow=managerQueue.locator('.ledger-row').filter({hasText:'场控小李'})
    await managerRow.getByRole('button',{name:'核对个人 GSV'}).click()
    const confirmation=pages.manager.getByRole('dialog',{name:'确认个人 GSV'})
    await expect(confirmation.getByAltText('接班凭据预览')).toBeVisible()
    await expect(confirmation.getByAltText('交班凭据预览')).toBeVisible()
    await confirmation.getByRole('button',{name:'确认个人 GSV',exact:true}).click()
    await expect(managerRow).toHaveCount(0)
    await first.reload()
    await expect(first.getByRole('region',{name:'我的月度台账'})).toContainText('部门经理已确认')
    expect(Number((await (await first.request.get(duty+'?month='+day.slice(0,7))).json()).confirmed_duty_gsv)).toBe(283)
  } finally {
    await Promise.all(contexts.map(context=>context.close()))
  }
})
