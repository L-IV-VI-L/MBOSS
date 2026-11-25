/** 从正式项目详情按日期读取税率、登记月度预计回款，重新打开项目再查回。 */
import { expect, test } from '@playwright/test'

test('项目经办人登记两档合同税率和跨月预计回款日，可按业务日期查回', async ({page}) => {
  test.setTimeout(90000)
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill('browser_round_pm')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ROUND_PM_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  const open = async (target=page) => {
    await target.goto('/pm/projects')
    await target.getByRole('row').filter({hasText:'工资分摊项目1'}).getByRole('button',{name:'查看项目详情'}).click()
    await target.getByRole('tab',{name:'收入约定'}).click()
  }
  await open()
  const panel = page.getByRole('region',{name:'项目收入约定'})
  const detail = (label:string) => panel.getByRole('heading',{name:label,exact:true}).locator('..').locator('strong')
  const selectDay = async (value:string) => {
    await expect(panel.getByRole('button',{name:'查询',exact:true})).toBeEnabled()
    await panel.getByLabel('业务日期',{exact:true}).fill(value)
    await panel.getByRole('button',{name:'查询',exact:true}).click()
    await expect(panel.getByRole('heading',{name:'合同开票税率'}).locator('..')).toContainText(value)
  }
  const editor = panel.getByRole('form',{name:'登记收入约定'})
  const submit = async () => {
    await editor.getByLabel('登记依据').fill('客户签订合同及回款安排')
    await editor.getByRole('button',{name:'保存约定'}).click()
    await expect(editor).toBeHidden()
  }
  async function rate(value:string) {
    await panel.getByRole('button',{name:'登记税率'}).click()
    await editor.getByRole('combobox',{name:'新开票税率'}).selectOption({label:value})
    await submit()
    await expect(detail('合同开票税率')).toHaveText(value)
  }
  await selectDay('2027-08-05')
  await rate('6%')
  await panel.getByRole('button',{name:'登记预计日期'}).click()
  await editor.getByLabel('新预计回款日').fill('2027-09-18')
  await submit()
  await expect(detail('预计回款日')).toHaveText('2027-09-18')
  await selectDay('2027-08-20')
  await rate('1%')
  await open()
  await selectDay('2027-08-19')
  await expect(detail('合同开票税率')).toHaveText('6%')
  await expect(detail('预计回款日')).toHaveText('2027-09-18')
  await page.setViewportSize({width:390,height:844})
  await selectDay('2027-09-01')
  await expect(detail('合同开票税率')).toHaveText('1%')
  await expect(detail('预计回款日')).toHaveText('未登记')
  expect(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()

  const other = await page.context().newPage()
  try {
    await open(other)
    const second = other.getByRole('region',{name:'项目收入约定'})
    await second.getByLabel('业务日期',{exact:true}).fill('2027-09-01')
    await second.getByRole('button',{name:'查询',exact:true}).click()
    await second.getByRole('button',{name:'登记预计日期'}).click()
    const pending = second.getByRole('form',{name:'登记收入约定'})
    await pending.getByLabel('新预计回款日').fill('2027-10-12')
    await pending.getByLabel('登记依据').fill('旧页面记录')
    await panel.getByRole('button',{name:'登记预计日期'}).click()
    await editor.getByLabel('新预计回款日').fill('2027-10-15')
    await submit()
    await expect(detail('预计回款日')).toHaveText('2027-10-15')
    await pending.getByRole('button',{name:'保存约定'}).click()
    await expect(second.getByRole('alert')).toBeVisible()
    await expect(pending).toBeHidden()
    await second.getByRole('button',{name:'重新查询'}).click()
    await expect(second.getByRole('heading',{name:'预计回款日'}).locator('..')).toContainText('2027-10-15')
  } finally {
    await other.close()
  }
})
