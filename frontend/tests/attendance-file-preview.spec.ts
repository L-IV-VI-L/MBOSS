/** 普通 HR 在同一个上传入口核对两种原表，原表的“已确认”不会生成台账记录。 */
import { expect, test } from '@playwright/test'

test('两种月出勤原表、折算附图和台账核对', async ({page}) => {
  const number = process.env.MBOSS_E2E_FEISHU_NUMBER!
  await page.goto('/login')
  await page.getByRole('textbox', {name:'登录名', exact:true}).fill(process.env.MBOSS_E2E_FEISHU_USER!)
  await page.getByLabel('密码', {exact:true}).fill(process.env.MBOSS_E2E_FEISHU_PASSWORD!)
  await page.getByRole('button', {name:'登录', exact:true}).click()
  await expect(page.getByRole('navigation', {name:'主导航'})).toBeVisible()
  await page.goto('/hr/attendance-months')
  const upload = page.getByRole('button', {name:'上传出勤表'})
  const modal = page.getByRole('dialog', {name:'出勤文件预览'})
  const choose = (key:string) => modal.getByLabel('出勤表（.xlsx）').setInputFiles({
    name:'合成出勤.xlsx', mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer:Buffer.from(process.env[key]!, 'base64'),
  })
  await upload.click()
  await choose('MBOSS_E2E_DAILY_FILE')
  await expect(modal).toContainText('逐日考勤汇总')
  await expect(modal).toContainText('工号姓名相符 1 条')
  await modal.getByLabel('原表复核').selectOption('pending')
  await expect(modal.getByRole('row').filter({hasText:'缺号样例'})).toContainText('未填写')
  await modal.getByLabel('原表复核').selectOption('notes')
  const matched = modal.getByRole('row').filter({hasText:number})
  await matched.getByRole('button', {name:'查看明细'}).click()
  await expect(modal).toContainText('正常(09:02),缺卡(-)')
  await expect(modal).toContainText('半天调休')
  const photo = modal.getByRole('img', {name:'原表 K2 折算说明'})
  await expect(photo).toBeVisible()
  await expect.poll(() => photo.evaluate(el => (el as HTMLImageElement).naturalWidth)).toBe(1)
  await modal.getByLabel('同月对照表（可选）').setInputFiles({name:'打卡原始记录.xlsx',
    mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from(process.env.MBOSS_E2E_GROUPED_FILE!,'base64')})
  await expect(modal).toContainText('同月两表匹配 1 人，本表待核 1 行，对照表待核 0 行')
  await expect(modal).toContainText('有 1 人应出勤天数不同')
  await modal.getByLabel('筛选两表差异').selectOption('应出勤有差异')
  await expect(matched).toContainText('对照表 21 天')
  await expect(modal.getByRole('region',{name:'同月对照明细'})).toContainText('09:00,18:00')
  await choose('MBOSS_E2E_GROUPED_FILE')
  await expect(modal).toContainText('分组月度汇总')
  await expect(photo).toHaveCount(0)
  await matched.getByRole('button', {name:'查看明细'}).click()
  await expect(modal).toContainText('09:00,18:00')
  await modal.getByRole('button', {name:'查看此人月度出勤'}).click()
  const filters = page.getByRole('form', {name:'月度出勤筛选'})
  await expect(filters.getByLabel('所属月份')).toHaveValue('2026-11')
  await expect(filters.getByLabel('工号', {exact:true})).toHaveValue(number)
  await expect(page.getByRole('row').filter({hasText:number})).toHaveCount(0)
})
