import { expect, test } from '@playwright/test'
import { demoConfig, demoMenu } from '../../../frontend/apps/guest-portal/demo'

test('one initial read per endpoint on an active table and one refresh per event burst', async ({ page }) => {
  const calls: string[] = []
  const responses: Record<string, unknown> = {
    access: { outlet_id: 'sample', access_id: 'guest', table_label: 'T1', visit_id: 'active' },
    config: demoConfig,
    menu: demoMenu,
    table: { table_label: 'T1', visit: { id: 'active', status: 'OPEN' }, requests: [], orders: [] },
  }
  await page.route('https://images.unsplash.com/**', route => route.abort())
  await page.route('**/api/v1/**', route => {
    const key = new URL(route.request().url()).pathname.split('/').pop()!
    calls.push(key)
    return route.fulfill({ json: responses[key] })
  })
  await page.addInitScript(() => {
    class Stream extends EventTarget {
      onopen?: () => void
      onmessage?: (event: MessageEvent) => void
      constructor() {
        super()
        window.addEventListener('test-stream', this.send)
        queueMicrotask(() => { this.onopen?.(); this.dispatchEvent(new Event('hb')) })
      }
      send = (event: Event) => this.onmessage?.(new MessageEvent('message', { data: JSON.stringify((event as CustomEvent).detail) }))
      close() { window.removeEventListener('test-stream', this.send) }
    }
    Object.defineProperty(window, 'EventSource', { value: Stream })
  })
  await page.goto('/menu?outlet=sample')
  await expect(page.locator('.dish-card').first()).toBeVisible()
  await page.waitForTimeout(550) // allow a spurious 250 ms stream-open refresh to surface
  expect([...calls].sort()).toEqual(['access', 'config', 'menu', 'table'])
  await page.evaluate(() => {
    for (const id of [1, 2, 3]) window.dispatchEvent(new CustomEvent('test-stream', { detail: { id, type: 'order.placed' } }))
  })
  await expect.poll(() => calls.slice(4)).toEqual(['table'])
})
