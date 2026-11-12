/** 可见本地预览：真实登录隔离测试库，窗口关闭后让父夹具回收服务和数据库。 */
import { chromium } from '@playwright/test'

const address = process.env.MBOSS_FRONTEND_URL
const password = process.env.MBOSS_E2E_ADMIN_PASSWORD
if (process.env.MBOSS_BROWSER_PREVIEW !== '1' || !address || !password || !/^http:\/\/127\.0\.0\.1:\d+$/.test(address)) {
  throw new Error('请通过 scripts/verify_models.py --frontend-preview 启动隔离预览。')
}

let browser
let expiry
try {
  // 使用临时浏览器上下文，不保存密码、会话文件或用户的日常浏览器配置。
  browser = await chromium.launch({ channel: 'msedge', headless: false, args: ['--start-maximized'] })
  const closed = new Promise(resolve => browser.once('disconnected', resolve))
  const context = await browser.newContext({ viewport: null, locale: 'zh-CN' })
  const page = await context.newPage()
  await page.goto(`${address}/login`)
  await page.getByRole('textbox', { name: '登录名', exact: true }).fill('browser_admin')
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('heading', { name: '你好，联验管理员' }).waitFor()
  await page.bringToFront()
  console.log(`UI preview ready: ${address} (isolated temporary database)`)
  // 最多保留四小时，防止遗忘窗口让临时库长期驻留；关闭窗口可立即清理。
  expiry = setTimeout(() => void browser.close(), 4 * 60 * 60 * 1000)
  await closed
} catch {
  // 不打印浏览器调用详情，避免表单值进入日志。
  console.error('可见预览未能完成，请检查本机 Edge 和隔离服务是否可用。')
  process.exitCode = 1
} finally {
  clearTimeout(expiry)
  await browser?.close()
}
