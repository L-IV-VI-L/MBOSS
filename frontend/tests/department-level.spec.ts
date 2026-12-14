import { expect, test, type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function openDepartments(page: Page, username: string, password: string) {
  await page.goto('/login')
  await page.getByRole('textbox', { name: '登录名', exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  const nav = page.getByRole('navigation', { name: '主导航' })
  const hr = nav.getByRole('button', { name: '人力资源', exact: true })
  if (await hr.getAttribute('aria-expanded') === 'false') await hr.click()
  await openWorkflowEntry(nav, '组织部门')
}

test('HR 在二级部门下建组，管理员调整上级后按新层级回查', async ({ page, browser }, info) => {
  test.setTimeout(100_000)
  await openDepartments(page, 'browser_hr05', process.env.MBOSS_E2E_HR05_PASSWORD!)
  const branch = page.getByRole('row').filter({ hasText: 'HR05-BRANCH' })
  await expect(branch).toContainText('第 2 级')
  await expect(branch).toContainText('层级演练中心')
  await page.getByRole('button', { name: '新建部门' }).click()
  const form = page.getByRole('dialog')
  await expect(form.locator('#business-code')).toHaveCount(0)
  await form.locator('#business-name').fill('层级直播组')
  await expect(form.getByRole('button', { name: '提交' })).toBeDisabled()
  const parentSelect = form.locator('.ant-select-selector').filter({ has: page.locator('#business-parent_id') })
  await parentSelect.click()
  const options = form.locator('.ant-select-dropdown:visible .ant-select-item-option')
  await expect(options.filter({ hasText: '无上级' })).toHaveCount(0)
  await options.filter({ hasText: 'HR05-BRANCH' }).click()
  await expect(form.getByRole('status')).toHaveText('保存后为第 3 级部门')
  await expect(form.locator('.ant-select-dropdown:visible')).toHaveCount(0)
  await page.screenshot({ path: info.outputPath('department-create-web.png'), fullPage: true })
  const desktop = page.viewportSize()!
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(form.locator('#business-name')).toHaveValue('层级直播组')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await form.locator('.ant-modal-content').screenshot({ path: info.outputPath('department-create-mobile.png') })
  // 窄屏仅显示部门关系；回到桌面完成建档并核对只读的部门编码列。
  await page.setViewportSize(desktop)
  await form.getByRole('button', { name: '提交' }).click()
  await expect(form).toBeHidden()
  const leaf = page.getByRole('row').filter({ hasText: '层级直播组' })
  await expect(leaf).toContainText(/D\d{4,}/)
  await expect(leaf).toContainText('第 3 级')
  await expect(leaf).toContainText('层级运营部')
  await expect(page.getByRole('button', { name: '调整上级' })).toHaveCount(0)

  const admin = await browser.newPage({ baseURL: new URL(page.url()).origin })
  try {
    await openDepartments(admin, 'browser_admin', process.env.MBOSS_E2E_ADMIN_PASSWORD!)
    const moving = admin.getByRole('row').filter({ hasText: 'HR05-BRANCH' })
    await expect(moving).toBeVisible()
    const action = moving.getByRole('button', { name: '调整上级', exact: true })
    if (await action.count()) await action.click()
    else {
      await moving.getByRole('button', { name: /^(更多)?操作$/ }).click()
      await admin.getByRole('menuitem', { name: '调整上级', exact: true }).click()
    }
    const edit = admin.getByRole('dialog')
    await expect(edit.getByRole('status')).toHaveText('保存后为第 2 级部门')
    await edit.locator('.ant-select-selector').filter({ has: admin.locator('#business-parent_id') }).click()
    const list = edit.locator('.ant-select-dropdown:visible .ant-select-item-option')
    // 搜索特定编号，避免把下拉框的虚拟滚动区误当作完整候选名单。
    const search = edit.locator('#business-parent_id')
    for (const excluded of ['HR05-BRANCH', '层级直播组']) {
      await search.fill(excluded)
      await expect(edit.locator('.ant-select-dropdown:visible .ant-empty')).toBeVisible()
    }
    await search.fill('无上级')
    await list.filter({ hasText: '无上级（顶级部门）' }).click()
    await expect(edit.getByRole('status')).toHaveText('保存后为第 1 级部门')
    await edit.getByRole('button', { name: '提交' }).click()
    await expect(edit).toBeHidden()
    await expect(moving).toContainText('第 1 级')
    await expect(moving).toContainText('无上级')
    await expect(admin.getByRole('row').filter({ hasText: 'HR05-EXISTING' })).toContainText('第 2 级')
    await page.reload()
    await expect(page.getByRole('row').filter({ hasText: 'HR05-ROOT' })).toBeVisible()
    await expect(leaf).toHaveCount(0)
  } finally { await admin.close() }
})
