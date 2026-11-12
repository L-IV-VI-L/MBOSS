/** 开发及联验保持浏览器同源；只代理本机 Django，不读取根目录凭证。 */
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const target = process.env.MBOSS_API_TARGET || 'http://127.0.0.1:8000'
const backend = new URL(target)
if (backend.protocol !== 'http:' || backend.hostname !== '127.0.0.1' || backend.username || backend.password || backend.pathname !== '/') {
  throw new Error('开发代理只允许无凭证的本机 HTTP 地址。')
}
// 保留原 Host/Origin，CSRF 按浏览器访问地址校验；生产由反向代理同源挂载 /api/。
const proxy = { '/api': { target, changeOrigin: false } }
export default defineConfig({
  plugins: [vue()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true, proxy },
  build: { target: ['chrome107', 'edge107'], sourcemap: false },
})
