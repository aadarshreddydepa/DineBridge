import { defineConfig, devices } from '@playwright/test'

// Runs against a stack that is already up: the Compose services (db, redis, api, worker) and the
// Vite dev server. See README.md. One worker and no retries: the specs share a real database and
// real rate limits, and a test that passes only on its second try is a bug to look at.
export default defineConfig({
  testDir: './specs',
  timeout: 60_000,
  expect: { timeout: 8_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  // The escalation spec waits out the real 60 and 120 second timers; run it with `npm run test:slow`.
  grepInvert: process.env.E2E_SLOW ? undefined : /@slow/,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:5173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
