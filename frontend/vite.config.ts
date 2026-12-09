import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.DINEBRIDGE_DEV_API_URL || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1', port: 5173,
    watch: { ignored: ['**/e2e/playwright-report/**', '**/e2e/test-results/**'] },
    proxy: {
      '/api': apiTarget,
      '/q': apiTarget,
      '/uploads': apiTarget,
    },
  },
})
