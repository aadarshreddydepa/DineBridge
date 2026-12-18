import { fileURLToPath } from 'node:url'
import { defineConfig, type Connect } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.DINEBRIDGE_DEV_API_URL || 'http://127.0.0.1:8000'

// Keep staff deep links on their own entry point, including setup links with query strings.
function staffRoutes({ middlewares }: { middlewares: Connect.Server }) {
  middlewares.use((req, _res, next) => {
    if (req.url && /^\/staff(?:[/?]|$)/.test(req.url)) {
      req.url = '/staff/index.html' + new URL(req.url, 'http://localhost').search
    }
    next()
  })
}

export default defineConfig(({ mode }) => {
  const single = mode === 'staff' || mode === 'guest'
  return {
    plugins: [
      react(),
      { name: 'staff-routes', configureServer: staffRoutes, configurePreviewServer: staffRoutes },
    ],
    resolve: { alias: { '@dinebridge': fileURLToPath(new URL('./packages', import.meta.url)) } },
    server: {
      host: '127.0.0.1', port: 5173,
      watch: { ignored: ['**/e2e/playwright-report/**', '**/e2e/test-results/**'] },
      proxy: { '/api': apiTarget, '/q': apiTarget, '/uploads': apiTarget },
    },
    build: {
      outDir: single ? 'dist-' + mode : 'dist',
      assetsDir: single ? 'assets/' + mode : 'assets',
      rollupOptions: {
        input: single ? (mode === 'staff' ? 'staff/index.html' : 'index.html') : ['index.html', 'staff/index.html'],
      },
    },
  }
})
