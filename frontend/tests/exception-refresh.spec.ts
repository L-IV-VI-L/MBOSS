import { expect, test } from '@playwright/test'

test('异常原单切回时保留意见，后台改版须核对，撤权后收起内容', async ({page}) => {
  let revision=1, status=200, actions=['feedback']
  const path='/api/pm/project-exceptions/'
  const menu={code:'pm.project_exception.menu.manage',name:'项目异常',path:'/pm/project-exceptions',parent:null,sort_order:1}
  const record=()=>({id:1,title:'验收专用异常',project_id:1,project_name:'验收品牌',month:'2031-03',
    status:'ASSIGNED',description:'核对本次异常',actions,revision,events:[]})
  await page.route('**/api/**',route=>{
    const url=new URL(route.request().url()).pathname
    if (url==='/api/core/auth/me/') return route.fulfill({json:{id:19,username:'test_operator',display_name:'运营',must_change_password:false}})
    if (url==='/api/core/auth/capabilities/') return route.fulfill({json:{platform_control:false}})
    if (url==='/api/rbac/menus/') return route.fulfill({json:{menus:[menu]}})
    if (url===path) return route.fulfill({json:{count:1,results:[record()],capabilities:{can_create:false}}})
    if (url===path+'options/') return route.fulfill({json:{projects:[],sources:[],assignees:[],verification_shifts:[]}})
    if (url===path+'1/') return route.fulfill({status,json:status===200?record():{code:status===403?'access_denied':'service_unavailable'}})
    return route.abort()
  })
  await page.goto('/pm/project-exceptions?exception_id=1')
  const drawer=page.locator('.ant-drawer-content')
  await drawer.getByRole('button',{name:'提交执行反馈'}).click()
  const dialog=page.locator('.ant-modal-content')
  const note=dialog.getByRole('textbox',{name:'执行反馈'})
  await note.fill('已核对三场，差异待确认')
  const refresh=async()=>{
    const checked=page.waitForResponse(resp=>new URL(resp.url()).pathname===path+'1/')
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
    await checked
  }
  status=503
  await refresh()
  await expect(dialog).toContainText('当前保留上次记录和已填内容')
  await expect(note).toHaveValue('已核对三场，差异待确认')
  status=200
  revision=2
  await refresh()
  await expect(dialog.getByRole('button',{name:'提交反馈'})).toBeDisabled()
  await dialog.getByRole('button',{name:'查看新版'}).click()
  await expect(note).toHaveValue('已核对三场，差异待确认')
  await expect(dialog.getByRole('button',{name:'提交反馈'})).toBeEnabled()
  actions=[]
  await refresh()
  await expect(dialog).toBeHidden()
  await expect(drawer.getByRole('button',{name:'提交执行反馈'})).toHaveCount(0)
  status=403
  await refresh()
  await expect(drawer).not.toContainText('验收专用异常')
  await expect(drawer).toContainText('权限')
})
