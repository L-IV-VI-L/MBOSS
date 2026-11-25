/** 普通 HR 在正式花名册下载模板，定位错行，整批导入并重复核对同一台账。 */
import { expect, test } from '@playwright/test'

test('首次入职 Excel 逐行预检、建档和重复导入', async ({page}) => {
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_roster_import')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ROSTER_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav = page.getByRole('navigation',{name:'主导航'})
  await nav.getByRole('button',{name:'人力资源',exact:true}).click()
  await nav.getByRole('link',{name:'员工花名册',exact:true}).click()
  const form = page.getByRole('dialog')
  async function open() {
    await page.getByRole('button',{name:'批量导入',exact:true}).click()
    await form.getByLabel('来源台账标识').fill('HR-EDGE')
  }
  async function preview(kind:'VALID'|'INVALID') {
    await form.getByLabel('首次入职工作簿').setInputFiles({name:'首次入职.xlsx',
      mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      buffer:Buffer.from(process.env['MBOSS_E2E_ROSTER_'+kind]!, 'base64')})
    await form.getByRole('button',{name:'预检文件'}).click()
  }
  await open()
  const download = page.waitForEvent('download')
  await form.getByRole('button',{name:'下载 Excel 模板'}).click()
  expect((await download).suggestedFilename()).toBe('mboss-roster-v3.xlsx')
  await preview('INVALID')
  await expect(form.getByRole('row').filter({hasText:'批量入职乙'})).toContainText('只能出现一次')
  await expect(form.getByRole('button',{name:'确认导入'})).toHaveCount(0)
  await preview('VALID')
  await form.getByRole('button',{name:'确认导入'}).click()
  await expect(form.getByText('已建档',{exact:true})).toHaveCount(2)
  await form.getByRole('button',{name:'关闭',exact:true}).last().click()
  await open()
  await preview('VALID')
  await expect(form.getByText('已导入，沿用原任用')).toHaveCount(2)
  await form.getByRole('button',{name:'确认导入'}).click()
  await expect(form.getByText('导入完成')).toBeVisible()
  await form.getByRole('button',{name:'关闭',exact:true}).last().click()
  await page.getByLabel('姓名或工号').fill('批量入职')
  await page.getByRole('button',{name:'查询',exact:true}).click()
  await expect(page.getByRole('row').filter({hasText:'批量入职'})).toHaveCount(2)
  await page.getByRole('row').filter({hasText:'批量入职甲'}).getByRole('button',{name:'查看详情'}).click()
  const details = page.locator('.ant-drawer-content:visible')
  await expect(details).toContainText('样例地址')
  await expect(details).toContainText('90000000001')
  await expect(details).not.toContainText('SAMPLE-')
  const grade = details.getByText('岗级',{exact:true}).locator('+ dd')
  await expect(grade).toHaveText('5')
  await page.keyboard.press('Escape')
  await page.getByRole('row').filter({hasText:'批量入职乙'}).getByRole('button',{name:'查看详情'}).click()
  await expect(grade).toHaveText('0')
})
