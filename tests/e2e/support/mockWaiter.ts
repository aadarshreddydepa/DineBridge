import type { Page } from '@playwright/test'

export async function mockWaiter(page: Page, overrides: Record<string, object> = {}) {
  const responses: Record<string, object> = {
    me: { id: 'staff', full_name: 'Test waiter', games_enabled: true },
    outlets: { outlets: [{ id: 'local', brand_name: 'Restaurant', name: 'Local', roles: ['WAITER'] }] },
    'my-tips': { amount_paise: 0, date: '2026-12-23' },
    tasks: { duty: [], requests: [], deliveries: [], pending_visits: [], upi_claims: [] }, games: { live_count: 2 },
    tables: { tables: [] }, queue: { lines: [] }, 'service-requests': { requests: [] },
    ...overrides,
  }
  await page.route('**/api/v1/**', route => {
    const name = new URL(route.request().url()).pathname.split('/').pop()!
    return route.fulfill({ json: responses[name] ?? {} })
  })
}
