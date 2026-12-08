/** 业务用例从系统侧栏按授权菜单定位它实际所属的分组。 */
import type { Locator } from '@playwright/test'

/** 已展开的分组保持原状，点击链接前只展开本次办理需要的那一组。 */
export async function openWorkflowEntry(navigation: Locator, name: string) {
  const target = navigation.page().getByRole('link', { name, exact: true, includeHidden: true })
  const section = navigation.locator('li.nav-workflow').filter({ has: target })
  const toggle = section.locator('button.nav-section')
  if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click()
  await section.getByRole('link', { name, exact: true }).click()
}
