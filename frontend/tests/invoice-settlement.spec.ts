/** 普通财务账号从九月结算办理十月开票，价税合计独立于确认收入。 */
import { expect, test, type Locator, type Page } from '@playwright/test'

async function rowAction(page:Page,row:Locator,name:string) {
  const direct = row.getByRole('button',{name,exact:true})
  // 保存后列表先清空再重取。需等真实行及其操作出现后再判断窄屏菜单。
  await expect(row).toBeVisible()
  const more = row.getByRole('button',{name:/^(更多)?操作$/})
  await expect(direct.or(more).first()).toBeVisible()
  if (await direct.count()) await direct.click()
  else {
    await more.click()
    await page.getByRole('menuitem',{name,exact:true}).click()
  }
}

test('按结算开票可保存首次调额理由，并分别核对收入和净开票', async ({page}, info) => {
  test.setTimeout(90000)
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_income_finance')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_INCOME_FINANCE_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  await page.goto('/finance/income')
  const source = page.getByRole('row').filter({hasText:'FIN02-SET-09'})
  await expect(source).toContainText('7100.00')
  await rowAction(page,source,'按结算开票')
  const form = page.getByRole('dialog',{name:'登记开票'})
  const gross = form.getByLabel('价税合计（元）',{exact:true})
  await expect(form.getByRole('status')).toContainText('7100.00')
  await expect(gross).toHaveValue('7100.00')
  const month = form.locator('#business-business_period_month')
  await expect(month).toHaveValue('2026-09')
  const basis = form.getByRole('region',{name:'业务月项目依据'})
  await basis.getByRole('button',{name:'查看业务月项目依据'}).click()
  const value = (label:string) => basis.getByText(label,{exact:true}).locator('+ dd')
  await expect(value('项目编号')).toHaveText('FIN02-P9821')
  // 页面金额和比例统一保留两位小数，原始 GSV 9250.125 仍由服务端按原精度取数。
  await expect(value('实际 GSV（元）')).toHaveText('9250.13')
  await expect(value('确认收入（元）')).toHaveText('6800.00')
  await expect(value('项目扣罚（元）')).toHaveText('60.50')
  await expect(value('已回款（元）')).toHaveText('1800.00')
  await expect(value('剩余应收（元）')).toHaveText('5000.00')
  await expect(basis.getByText('合同佣金率',{exact:true}).locator('+ dd')).toHaveText(['5.00%','6.25%'])
  await expect(basis).toContainText('FIN02-GSV')
  await expect(gross).toHaveValue('7100.00')
  // 经办人已填写票面金额后改变业务月，旧来源清空，手工金额继续保留。
  await gross.fill('6900.25')
  await month.fill('2026-10')
  await expect(basis.getByText('FIN02-GSV',{exact:false})).toHaveCount(0)
  await basis.getByRole('button',{name:'查看业务月项目依据'}).click()
  await expect(basis).toContainText('回款截至 2026-10-31')
  await expect(value('确认收入（元）')).toHaveText('暂无确认值')
  await expect(form).toContainText('该项目当月没有可用的已确认结算金额')
  await expect(gross).toHaveValue('6900.25')
  await month.fill('2026-09')
  const input = form.getByLabel('关联结算单（选填）',{exact:true})
  await expect(input).toBeEnabled()
  await input.click()
  await form.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'FIN02-SET-09'}).click()
  await expect(gross).toHaveValue('6900.25')
  const desktop = process.env.MBOSS_E2E_JOB_PRESETS === '1'
  if (!desktop) await page.setViewportSize({width:390,height:844})
  for (const [field,value] of Object.entries({settlement_period_month:'2026-09',issued_on:'2026-10-06',
    subject_code:'EDGE-SALES',issuer_name:'合成销售方',invoice_type:'普通发票',invoice_no:'FIN04-EDGE-OCT',
    source_record_key:'FIN04-EDGE-VOUCHER'})) await form.locator('#business-'+field).fill(value)
  await form.getByRole('button',{name:'提交'}).click()
  await expect(form.getByRole('alert')).toContainText('请填写首次调额理由')
  const reason = '双方按本次实际开票清单确认金额'
  await form.getByLabel('首次调额理由').fill(reason)
  await form.getByRole('button',{name:'提交'}).click()
  await expect(form).toBeHidden()
  const row = page.getByRole('row').filter({hasText:'FIN04-EDGE-OCT'})
  if (desktop) {
    await expect(row).toContainText('6900.25')
    await expect(row).toContainText('草稿')
    await expect(row.getByRole('button',{name:'确认开票'})).toHaveCount(0)
    const result = await page.request.get('/api/finance/invoices/')
    const invoice = (await result.json()).results.find((item:{invoice_no:string}) => item.invoice_no === 'FIN04-EDGE-OCT')
    expect(invoice.actions).not.toContain('confirm')
    return
  }
  await rowAction(page,row,'确认开票')
  const confirm = page.getByRole('dialog',{name:'确认开票'})
  await expect(confirm).toContainText('6900.25')
  await confirm.getByRole('button',{name:'提交'}).click()
  await expect(confirm).toBeHidden()
  await expect(row).toContainText('已确认')
  await rowAction(page,row,'查看详情')
  const drawer = page.locator('.ant-drawer-content:visible')
  for (const text of ['FIN02-SET-09','7100.00','6900.25',reason]) await expect(drawer).toContainText(text)
  const review = drawer.getByRole('region',{name:'业务月项目依据'})
  await review.getByRole('button',{name:'查看业务月项目依据'}).click()
  await expect(review.getByText('确认收入（元）',{exact:true}).locator('+ dd')).toHaveText('6800.00')
  await expect(review).toContainText('2026-09-16 至 2026-09-30')
  expect(await review.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBeTruthy()
  await review.screenshot({path:info.outputPath('invoice-project-basis-mobile.png'),animations:'disabled'})
  await page.keyboard.press('Escape')
  await page.goto('/finance/reconciliation')
  const period = page.getByLabel('所属月份')
  const project = page.getByRole('row').filter({hasText:'青禾品牌'})
  for (const [date,income,invoiced] of [['2026-09','7100.00','0.00'],['2026-10','0.00','6900.25']]) {
    await period.fill(date)
    for (const [label,amount] of [['当月最终结款收入（元）',income],['本月净开票（元）',invoiced]]) {
      const index = await page.getByRole('columnheader',{name:label,exact:true}).evaluate(cell=>(cell as HTMLTableCellElement).cellIndex)
      await expect(project.getByRole('cell').nth(index)).toHaveText(amount)
    }
  }
})
