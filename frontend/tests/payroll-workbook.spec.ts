/** 普通 HR 通过正式工作台对两人的工资标准和实际社保账单进行导入、复核及回查。 */
import { expect, test } from '@playwright/test'

test.beforeEach(async ({page})=>{
  await page.goto('/login')
  await page.getByRole('textbox',{name:'登录名',exact:true}).fill('browser_round_hr')
  await page.getByLabel('密码',{exact:true}).fill(process.env.MBOSS_E2E_ROUND_HR_PASSWORD!)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  const nav=page.getByRole('navigation',{name:'主导航'})
  await nav.getByRole('button',{name:'人力资源',exact:true}).click()
  await nav.getByRole('link',{name:'员工花名册',exact:true}).click()
})

test('员工详情手工登记、更正并确认所属月社保账单', async ({page})=>{
  const name='薪保录入甲'
  await page.getByLabel('姓名或工号').fill(name)
  await page.getByRole('button',{name:'查询',exact:true}).click()
  await page.getByRole('row').filter({hasText:name}).getByRole('button',{name:'查看详情'}).click()
  await page.getByRole('button',{name:'查看社保账单'}).click()
  const bill=page.getByRole('dialog',{name:name+' · 社保账单'})
  await bill.getByLabel('账单所属月').fill('2026-12')
  await bill.getByRole('button',{name:'登记社保账单'}).click()
  const form=bill.getByRole('form',{name:'社保账单录入'})
  await form.getByLabel('账单依据').fill('十二月账单')
  await form.getByLabel('缴费基数').fill('5000')
  await form.getByRole('button',{name:'保存草稿'}).click()
  await expect(form.getByRole('alert')).toContainText('个人养老')
  for(const [label,value] of Object.entries({'个人养老':'100.01','个人医疗':'15.02','个人失业':'0',
                                              '单位养老':'210','单位医疗':'40','单位失业':'5'}))
    await form.getByLabel(label,{exact:true}).fill(value)
  await expect(form.getByRole('alert')).toHaveCount(0)
  const total=form.getByRole('row',{name:/合计/})
  await expect(total).toContainText('115.03')
  await expect(total).toContainText('255.00')
  await page.setViewportSize({width:390,height:844})
  const fits=await form.locator('table').evaluate(el=>el.getBoundingClientRect().right<=window.innerWidth)
  expect(fits).toBeTruthy()
  await form.getByRole('button',{name:'保存草稿'}).click()
  await expect(bill.getByRole('heading',{name:'版本 1 · 草稿'})).toBeVisible()
  await bill.getByRole('button',{name:'核对并确认'}).click()
  await bill.getByRole('button',{name:'确认账单'}).click()
  await bill.getByRole('button',{name:'更正账单'}).click()
  await expect(form.getByLabel('个人失业',{exact:true})).toHaveValue('0.00')
  await form.getByLabel('单位养老',{exact:true}).fill('215')
  await form.getByRole('button',{name:'保存草稿'}).click()
  await expect(form.getByRole('alert')).toContainText('更正原因')
  await form.getByLabel('更正原因').fill('补记单位养老 5 元')
  await expect(form.getByRole('alert')).toHaveCount(0)
  await form.getByRole('button',{name:'保存草稿'}).click()
  await expect(bill.getByRole('heading',{name:'版本 1 · 已确认'})).toBeVisible()
  await expect(bill.locator('article').filter({hasText:'版本 1 · 已确认'})).toContainText('当前有效账单')
  const second=bill.locator('article').filter({has:page.getByRole('heading',{name:'版本 2 · 草稿'})})
  await expect(second).toContainText('260.00 元')
  await second.getByRole('button',{name:'核对并确认'}).click()
  await bill.getByRole('button',{name:'确认账单'}).click()
  await expect(bill.getByRole('heading',{name:'版本 2 · 已确认'})).toBeVisible()
  await expect(bill.locator('article').filter({hasText:'当前有效账单'})).toContainText('版本 2 · 已确认')
})

test('两人工资与社保导入、错误行修正、重送及分项确认', async ({page})=>{
  test.setTimeout(105000)
  const form=page.getByRole('dialog',{name:'工资社保导入'})
  async function preview(doc:string, env:string) {
    await form.getByLabel(doc+'工作簿').setInputFiles({name:'批量.xlsx',
      mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      buffer:Buffer.from(process.env[env]!, 'base64')})
    await form.getByRole('button',{name:'预检文件'}).click()
  }
  for(const [kind,label,env] of [['wage','工资标准','MBOSS_E2E_WAGE_BOOK'],['social','社保账单','MBOSS_E2E_SOCIAL_BOOK']]){
    for(const repeat of [false,true]){
      await page.getByRole('button',{name:'工资社保导入',exact:true}).click()
      await form.getByRole('radio',{name:label}).check()
      await form.getByLabel('来源台账标识').fill('人事样本-'+kind)
      if(!repeat){
        const downloaded=page.waitForEvent('download')
        await form.getByRole('button',{name:'下载 Excel 模板'}).click()
        expect((await downloaded).suggestedFilename()).toBe('mboss-'+kind+'-v2.xlsx')
        if(kind==='social'){
          await preview(label,'MBOSS_E2E_BAD_SOCIAL_BOOK')
          await expect(form.getByRole('row').filter({hasText:'XLSX-B'})).toContainText('请逐项填写')
          await expect(form.getByRole('button',{name:'确认导入'})).toHaveCount(0)
        }
      }
      await preview(label,env)
      await expect(form.getByText(repeat?'沿用原版本':'待登记草稿',{exact:true})).toHaveCount(2)
      if(kind==='social'){
        await expect(form.getByRole('row').filter({hasText:'XLSX-B'})).toContainText('个人 117.00')
        await expect(form.getByRole('row').filter({hasText:'XLSX-B'})).toContainText('单位 255.00')
      }
      await form.getByRole('button',{name:'确认导入'}).click()
      await expect(form.getByText('导入完成')).toBeVisible()
      await form.getByRole('button',{name:'关闭',exact:true}).last().click()
      await expect(form).toBeHidden()
    }
  }
  for(const [name,base] of [['薪保录入甲','2800.00'],['薪保录入乙','3200.00']]){
    await page.getByLabel('姓名或工号').fill(name)
    await page.getByRole('button',{name:'查询',exact:true}).click()
    await page.getByRole('row').filter({hasText:name}).getByRole('button',{name:'查看详情'}).click()
    await page.getByRole('button',{name:'查看工资标准'}).click()
    const wages=page.getByRole('dialog',{name:name+' · 工资标准'})
    await wages.getByRole('button',{name:'确认标准'}).click()
    await expect(wages.getByText(base+' 元',{exact:true})).toBeVisible()
    await wages.getByRole('button',{name:'确认采用'}).click()
    await expect(wages.getByText('版本 1 · 2026-11-01 起',{exact:true})).toBeVisible()
    await wages.getByRole('button',{name:'关闭',exact:true}).last().click()
    await page.getByRole('button',{name:'查看社保账单'}).click()
    const bill=page.getByRole('dialog',{name:name+' · 社保账单'})
    await bill.getByLabel('账单所属月').fill('2026-11')
    await bill.getByRole('button',{name:'核对并确认'}).click()
    await expect(bill.getByText('单位 · 养老')).toBeVisible()
    await expect(bill.getByText('117.00 元',{exact:true})).toBeVisible()
    await expect(bill.getByText('255.00 元',{exact:true})).toBeVisible()
    await bill.getByRole('button',{name:'确认账单'}).click()
    await expect(bill.getByRole('heading',{name:'版本 1 · 已确认'})).toBeVisible()
    await bill.getByRole('button',{name:'关闭',exact:true}).last().click()
    await page.locator('.ant-drawer-content:visible').getByRole('button',{name:/关闭|Close/}).click()
  }
})
