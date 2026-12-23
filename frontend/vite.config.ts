import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: { proxy: Object.fromEntries(['/api', '/c/', '/ro/'].map(path => [path, { target: 'http://127.0.0.1:8765', ws: true }])) },
  build: { chunkSizeWarningLimit: 1000 },
})
