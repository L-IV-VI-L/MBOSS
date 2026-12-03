/** 用模拟经营截图验证真实本机 OCR、候选采纳和本月累计。运行机需有可用识别引擎。 */
import { expect, test, type Page } from '@playwright/test'
import { writeFile } from 'node:fs/promises'

type Metric = { label: string; value: string }

async function dashboardImage(page: Page, metrics: Metric[], cards: boolean): Promise<Buffer> {
  const png = await page.evaluate(({ metrics, cards }) => {
    const canvas = document.createElement('canvas')
    canvas.width = 1050
    canvas.height = cards ? 350 : 455
    const g = canvas.getContext('2d')!
    g.fillStyle = '#f4f6fa'
    g.fillRect(0, 0, canvas.width, canvas.height)
    function label(value: string, x: number, y: number, size: number, color: string) {
      g.font = size + 'px "Microsoft YaHei", Arial, sans-serif'
      g.fillStyle = color
      g.fillText(value, x, y)
    }
    label('直播数据概览', 32, 61, 32, '#1d2939')
    label('模拟测试数据', 827, 58, 21, '#475467')
    metrics.forEach((metric, index) => {
      const x = cards ? 25 + 335 * index : 25
      const y = cards ? 100 : 90 + 105 * index
      g.fillStyle = '#ffffff'
      g.fillRect(x, y, cards ? 320 : 1000, cards ? 180 : 88)
      label(metric.label, x + 20, y + (cards ? 54 : 52), 30, '#344054')
      label(metric.value, x + (cards ? 20 : 390), y + (cards ? 128 : 54), 42, '#101828')
    })
    return canvas.toDataURL('image/png').split(',')[1]
  }, { metrics, cards })
  return Buffer.from(png, 'base64')
}

async function loginHost(page: Page) {
  await page.goto('/login')
  await page.getByLabel('登录名', { exact: true }).fill('browser_gsv_host')
  await page.getByLabel('密码', { exact: true }).fill(process.env.MBOSS_E2E_GSV_HOST_PASSWORD!)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('button', { name: '账号菜单' })).toBeVisible()
}

test('本机识别多指标模拟截图，主播核对上下播读数并提交差额', async ({ page }, info) => {
  test.setTimeout(150000)
  await page.setViewportSize({ width: 390, height: 844 })
  await loginHost(page)
  await page.goto('/pm/self-gsv')
  await page.getByLabel('业务月份').fill('2026-11')
  await page.getByRole('button', { name: '登记读数' }).click()
  const form = page.getByRole('dialog')
  const before = form.getByLabel('上播前累计 GSV（元）')
  const after = form.getByLabel('下播时累计 GSV（元）')

  const first = await dashboardImage(page, [
    { label: '累计 GMV', value: '32,400.00' }, { label: '累计 GSV', value: '20,000.00' },
    { label: '退款金额', value: '380.00' },
  ], false)
  const last = await dashboardImage(page, [
    { label: '累计 GMV', value: '38,900.00' }, { label: '累计 GSV', value: '23,500.50' },
    { label: '退款金额', value: '510.00' },
  ], true)
  for (const [name, image, target, value] of [
    ['上播前', first, '留存截图', 20000], ['下播时', last, '下播截图（选填）', 23500.5],
  ] as const) {
    await writeFile(info.outputPath(name + '.png'), image)
    const recognition = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/recognize/'), { timeout: 45000 })
    await form.getByLabel(target, { exact: true }).setInputFiles({ name: name + '.png', mimeType: 'image/png', buffer: image })
    const response = await recognition
    expect(response.status()).toBe(200)
    expect((await response.json()).candidates.map(Number)).toEqual([value])
    const input = name === '上播前' ? before : after
    await expect(input).toHaveValue('')
    const panels = form.getByRole('region', { name: '截图 GSV 识别' })
    await panels.last().getByRole('button', { name: '填入' + name, exact: true }).click()
    expect(Number(await input.inputValue())).toBe(value)
  }
  await expect(form.locator('.delta')).toContainText('3,500.50')
  await expect(form.getByRole('button', { name: '提交登记' })).toBeEnabled()
  await page.screenshot({ path: info.outputPath('手机核对截图读数.png'), animations: 'disabled' })
  await expect(page.getByRole('group', { name: '已提交登记' })).toContainText('0.00')
  await form.getByRole('button', { name: '提交登记' }).click()
  await expect(form).not.toBeVisible()
  await expect(page.getByRole('group', { name: '已提交登记' })).toContainText('3,500.50')
  await expect(page.getByRole('group', { name: '已复核登记' })).toContainText('0.00')
})

test('对模拟经营图片分别识别万元、零值、多个读数及无 GSV 的情况', async ({ page }, info) => {
  test.setTimeout(120000)
  await loginHost(page)
  const csrf = await (await page.request.get('/api/core/auth/csrf/')).json()
  const own = await (await page.request.get('/api/pm/self-gsv/?month=2026-11&mode=self')).json()
  const endpoint = '/api/pm/self-gsv/' + own.rows[0].participant_id + '/recognize/'
  const examples: { name: string; metrics: Metric[]; expected: number[] }[] = [
    { name: '万元', metrics: [{ label: '累计 GSV（万元）', value: '2.50' }], expected: [25000] },
    { name: '零值', metrics: [{ label: '累计 GSV', value: '0.00' }, { label: '退款金额', value: '80.00' }], expected: [0] },
    { name: '两个读数', metrics: [{ label: '上播前 GSV', value: '650.25' }, { label: '下播时 GSV', value: '990.50' }], expected: [650.25, 990.5] },
    { name: '只有其他指标', metrics: [{ label: '累计 GMV', value: '19,800.00' }, { label: '退款金额', value: '80.00' }], expected: [] },
  ]
  for (const example of examples) {
    const buffer = await dashboardImage(page, example.metrics, false)
    await writeFile(info.outputPath(example.name + '.png'), buffer)
    const response = await page.request.post(endpoint, {
      headers: { 'X-CSRFToken': csrf.csrf_token, Referer: page.url() },
      multipart: { screenshot: { name: '模拟.png', mimeType: 'image/png', buffer } },
    })
    expect(response.status(), example.name).toBe(200)
    expect((await response.json()).candidates.map(Number).sort((a: number, b: number) => a - b), example.name).toEqual(example.expected)
  }
})
