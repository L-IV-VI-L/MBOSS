/** 开发及联验保持浏览器同源；只代理本机 Django，不读取根目录凭证。 */
import { existsSync, readdirSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { basename, dirname, join, resolve } from 'node:path'
import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'

/** 5174 切换版本后，已打开的标签页仍能按原文件名加载尚未访问的菜单。 */
const previousAcceptanceAssets: Plugin = {
  name: 'mboss-acceptance-assets',
  configurePreviewServer(server) {
    const { root, build } = server.config
    const current = resolve(root, build.outDir)
    const archive = resolve(root, '../.cache/acceptance-frontend')
    const releaseId = /^[0-9a-f]{32}$/
    if (dirname(current) !== archive || !releaseId.test(basename(current))) return

    // 当前版本由 Vite 正常提供。索引只含完整构建中带哈希的前端脚本与样式。
    const currentFiles = new Set(readdirSync(join(current, 'assets')))
    const previous = new Map<string, string>()
    for (const release of readdirSync(archive, { withFileTypes: true })) {
      if (!release.isDirectory() || !releaseId.test(release.name) || release.name === basename(current)) continue
      const dir = join(archive, release.name)
      if (!existsSync(join(dir, 'index.html')) || !existsSync(join(dir, 'assets'))) continue
      for (const asset of readdirSync(join(dir, 'assets'), { withFileTypes: true })) {
        if (asset.isFile() && !currentFiles.has(asset.name) && /^[\w.-]+-[\w-]{8,}\.(js|css)$/.test(asset.name)) {
          previous.set('/' + asset.name, join(dir, 'assets', asset.name))
        }
      }
    }
    server.middlewares.use('/assets', (req, res, next) => {
      const file = previous.get((req.url ?? '').split('?', 1)[0])
      if (!file || (req.method !== 'GET' && req.method !== 'HEAD')) return next()
      readFile(file).then(bytes => {
        res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript; charset=utf-8' : 'text/css; charset=utf-8')
        res.setHeader('Content-Length', bytes.length)
        res.end(req.method === 'HEAD' ? undefined : bytes)
      }, next)
    })
  },
}

const target = process.env.MBOSS_API_TARGET || 'http://127.0.0.1:8000'
const backend = new URL(target)
if (backend.protocol !== 'http:' || backend.hostname !== '127.0.0.1' || backend.username || backend.password || backend.pathname !== '/') {
  throw new Error('开发代理只允许无凭证的本机 HTTP 地址。')
}
// 保留原 Host/Origin，CSRF 按浏览器访问地址校验；生产由反向代理同源挂载 /api/。
const proxy = { '/api': { target, changeOrigin: false } }
export default defineConfig({
  plugins: [vue(), previousAcceptanceAssets],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true, proxy },
  build: { target: ['chrome107', 'edge107'], sourcemap: false },
})
