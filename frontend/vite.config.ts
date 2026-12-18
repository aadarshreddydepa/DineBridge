import { fileURLToPath } from 'node:url'
import { defineConfig, type Connect } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.DINEBRIDGE_DEV_API_URL || 'http://127.0.0.1:8000'

// Keep staff and administration deep links on their own entry point, including setup links with query strings.
function portalRoutes({ middlewares }: { middlewares: Connect.Server }) {
  middlewares.use((req, _res, next) => {
    const portal = req.url?.match(/^\/(staff|admin)(?:[/?]|$)/)?.[1]
    if (req.url && portal) {
      req.url = `/${portal}/index.html` + new URL(req.url, 'http://localhost').search
    }
    next()
  })
}

export default defineConfig(({ mode }) => {
  const single = mode === 'staff' || mode === 'admin' || mode === 'guest'
  return {
    plugins: [
      react(),
      { name: 'portal-routes', configureServer: portalRoutes, configurePreviewServer: portalRoutes },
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
        input: single ? (mode === 'guest' ? 'index.html' : `${mode}/index.html`) : ['index.html', 'staff/index.html', 'admin/index.html'],
      },
    },
  }
})
