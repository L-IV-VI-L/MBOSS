/** 普通岗位通过工作台办理跨项目工资和管理层成本，一个项目一笔，保留余额及更正记录。 */
import { expect,test,type Locator,type Page } from '@playwright/test'
import { openWorkflowEntry } from './workflow-navigation'

async function enter(page: Page,user: string,password: string) {
  await page.goto('/login')
  await page.getByLabel('登录名',{exact:true}).fill(user)
  await page.getByLabel('密码',{exact:true}).fill(password)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  await nav.getByRole('button',{name:'项目管理',exact:true}).click()
  await openWorkflowEntry(nav, '项目人工分摊')
}
async function selectMatching(select: Locator, label: RegExp) {
  const option=select.getByRole('option',{name:label})
  await expect(option).toHaveCount(1)
  await select.selectOption((await option.getAttribute('value'))!)
}

const roleProjects=[process.env.MBOSS_E2E_ROLE_PROJECT_A ?? '测试品牌 1',process.env.MBOSS_E2E_ROLE_PROJECT_B ?? '测试品牌 2']
const managerProjects=[process.env.MBOSS_E2E_MANAGE_PROJECT_A ?? '均摊甲品牌',process.env.MBOSS_E2E_MANAGE_PROJECT_B ?? '均摊乙品牌']

test('两个项目各承担本项目的场控提成，非提成工资只均分一次',async ({page})=>{
  await enter(page,process.env.MBOSS_E2E_ROLE_COST_USER ?? 'role_cost_writer',process.env.MBOSS_E2E_ROLE_COST_PASSWORD!)
  await page.getByRole('button',{name:'按项目数分摊'}).click()
  const form=page.getByRole('dialog')
  await selectMatching(form.getByLabel('已确认人员成本'),/跨项目场控/)
  await form.getByRole('button',{name:'核对项目'}).click()
  await expect(form).toContainText('6000.00 元为非提成人工')
  for (const [i,[commission,total]] of [['1000.00','4000.00'],['600.00','3600.00']].entries()) {
    const row=form.locator('.line').filter({hasText:roleProjects[i]})
    await expect(row).toContainText('本项目提成 '+commission+' 元')
    await expect(row).toContainText(total+' 元')
    await row.getByRole('checkbox').check()
  }
  await form.getByLabel('分摊依据').fill('当月两项目工资原单已核对')
  await form.getByRole('button',{name:'确认分摊',exact:true}).click()
  await expect(page.getByRole('row').filter({hasText:'跨项目场控'}).filter({hasText:'4000.00'})).toHaveCount(1)
  await expect(page.getByRole('row').filter({hasText:'跨项目场控'}).filter({hasText:'3600.00'})).toHaveCount(1)
})

test('管理层按比例和金额分摊，更正为当月不参与后回查两版',async ({page})=>{
  await enter(page,process.env.MBOSS_E2E_MANAGEMENT_USER ?? 'management_writer',process.env.MBOSS_E2E_MANAGEMENT_WRITER_PASSWORD!)
  await page.getByRole('button',{name:'管理层成本分摊'}).click()
  const form=page.getByRole('dialog')
  await selectMatching(form.getByLabel('人员成本原单'),/样例选部门经理/)
  await form.getByLabel('是否参与项目分摊').selectOption('yes')
  await form.getByLabel('承担项目').selectOption({label:managerProjects[0]})
  await form.getByLabel('分摊比例（%）').fill('25')
  await form.getByRole('button',{name:'添加项目'}).click()
  await form.getByLabel('承担项目').nth(1).selectOption({label:managerProjects[1]})
  await form.getByLabel('填写方式').nth(1).selectOption('amount')
  await form.getByLabel('指定金额（元）').fill('220')
  await form.getByLabel('分摊依据或更正原因').fill('按项目核实的管理投入')
  await form.getByRole('button',{name:'核对分摊金额'}).click()
  await expect(form.getByText('已分 520.00 元')).toBeVisible()
  await expect(form.getByText('余额 680.00 元')).toBeVisible()
  await form.getByRole('button',{name:'确认管理层分摊'}).click()
  await expect(form.getByText(/第 1 版 · 参与分摊/)).toBeVisible()
  await form.getByLabel('是否参与项目分摊').selectOption('no')
  await form.getByLabel('分摊依据或更正原因').fill('财务确认由公司承担')
  await form.getByRole('button',{name:'核对分摊金额'}).click()
  await expect(form.getByText('余额 1200.00 元',{exact:true})).toBeVisible()
  await form.getByRole('button',{name:'确认管理层分摊'}).click()
  await expect(form.getByText(/第 2 版 · 本月不参与/)).toBeVisible()
  await form.getByText(/第 1 版 · 参与分摊/).click()
  await expect(form.getByText(managerProjects[0]+' · 300.00 元',{exact:false})).toBeVisible()
})
