/** 隔离数据库夹具提供后端地址和一次性凭证；浏览器测试不连接开发数据库。 */
import { defineConfig } from '@playwright/test'

if (!process.env.MBOSS_FRONTEND_URL || !process.env.MBOSS_E2E_ADMIN_PASSWORD) throw new Error('请从 scripts/verify_models.py --frontend 启动浏览器联验。')
export default defineConfig({
  testDir: './tests',
  outputDir: '../.cache/frontend-test-results',
  workers: 1,
  retries: 0,
  timeout: 40000,
  expect: { timeout: 10000 },
  reporter: 'list',
  use: {
    baseURL: process.env.MBOSS_FRONTEND_URL,
    channel: 'msedge',
    headless: true,
    // 仅本机隔离部署演练使用临时自签证书，普通浏览器和正式部署不放宽证书检查。
    ignoreHTTPSErrors: process.env.MBOSS_DEPLOYMENT_CHECK === '1' && /^https:\/\/127\.0\.0\.1:\d+$/.test(process.env.MBOSS_FRONTEND_URL),
    viewport: { width: 1440, height: 1000 },
    trace: 'off', screenshot: 'off', video: 'off',
  },
})
