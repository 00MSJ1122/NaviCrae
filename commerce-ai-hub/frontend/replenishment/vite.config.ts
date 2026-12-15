import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: '/static/replenishment/',
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8015',
      '/auth': 'http://127.0.0.1:8015',
    },
  },
  build: {
    manifest: true,
    outDir: '../../src/commerce_hub/entrypoints/web/static/replenishment',
    emptyOutDir: true,
  },
})
