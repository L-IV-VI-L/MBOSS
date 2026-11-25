/** 旧 ROI 经办授权不会打开 HR 新方案库，已撤下的工作台入口不再可见。 */
import {expect,test} from '@playwright/test'
test('旧 ROI 菜单不显示也不授予新方案权限',async({page})=>{
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_roi_hr')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ROI_HR_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible()
  await page.goto('/hr/performance-schemes')
  await expect(page).toHaveURL(/\/$/)
  expect((await page.request.get('/api/hr/performance-schemes/')).status()).toBe(403)
  await page.goto('/hr/roi-plans')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByText('整月 ROI 方案',{exact:true})).toHaveCount(0)
})
