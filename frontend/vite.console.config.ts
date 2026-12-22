import { fileURLToPath } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  base: './',
  plugins: [vue()],
  publicDir: false,
  // Escape embedded component styles so generated JS has no trailing whitespace.
  esbuild: { supported: { 'template-literal': false } },
  build: {
    outDir: fileURLToPath(new URL('../src/cloud_nte/game/inspection/static', import.meta.url)),
    emptyOutDir: true,
    rollupOptions: {
      input: fileURLToPath(new URL('./console.html', import.meta.url)),
      output: { entryFileNames: 'control.js' },
    },
  },
})
