import { expect, test } from '@playwright/test'
import { demoConfig, demoMenu } from '../../../frontend/apps/guest-portal/demo'

for (const width of [320, 393, 768, 1280]) {
  test(`kitchen progress stays separate from the bill at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 })
    await page.addInitScript(() => Object.defineProperty(window, 'EventSource', { value: undefined }))
    await page.route('https://images.unsplash.com/**', route => route.abort())
    const responses: Record<string, unknown> = {
      access: { outlet_id: 'sample', access_id: 'guest', table_label: 'Left Most' },
      config: { ...demoConfig, games: { enabled: true } },
      menu: demoMenu,
      table: {
        table_label: 'Left Most', visit: { id: 'visit', status: 'OPEN' }, requests: [],
        table_subtotal_paise: 43800,
        orders: [{ id: 'order', display_ref: 'Left Most-1-1', lines: [{
          id: 'dish', item_name: 'Avocado and Chickpea Salad', quantity: 2, notes: 'Extra dressing',
          queued_qty: 0, preparing_qty: 1, ready_qty: 1, served_qty: 0, cancelled_qty: 0,
        }] }],
      },
    }
    await page.route('**/api/v1/**', route => route.fulfill({ json: responses[new URL(route.request().url()).pathname.split('/').pop()!] }))
    await page.goto('/menu?outlet=sample')
    await expect(page.getByRole('button', { name: 'Play', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Our table', exact: true }).click()
    const progress = page.getByTestId('table-orders')
    await expect(progress).toContainText('Extra dressing')
    await expect(progress).toContainText('1 cooking · 1 ready')
    await expect(progress).not.toContainText(/₹|bill|total/i)
    await expect(page.locator('body')).toHaveJSProperty('scrollWidth', width)
    if (width <= 600) {
      const tops = await page.locator('.mobile-nav button').evaluateAll(buttons => buttons.map(b => b.getBoundingClientRect().top))
      expect(new Set(tops).size).toBe(1)
    }
    await page.getByRole('button', { name: 'Bill', exact: true }).click()
    await expect(page.getByTestId('table-subtotal')).toContainText('₹438')
    await expect(page.getByText('Ask for the bill')).toBeVisible()
  })
}
