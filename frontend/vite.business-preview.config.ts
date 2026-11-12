/** 业务预览由隔离夹具单独构建，产物放入项目缓存。 */
import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  build: {
    outDir: '../.cache/business-preview/build',
    emptyOutDir: true,
    target: ['chrome107', 'edge107'],
    rolldownOptions: { input: fileURLToPath(new URL('business-preview.html', import.meta.url)) },
  },
})
