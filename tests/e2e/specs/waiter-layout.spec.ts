import { expect, test } from '@playwright/test'
import { mockWaiter } from '../support/mockWaiter'

for (const width of [320, 393]) {
  test(`waiter controls fit one row and show only relevant tasks at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 740 })
    const pending = { started_at: new Date().toISOString(), lines: [] }
    await mockWaiter(page, {
      tables: { tables: [{ id: '1', label: 'Left Most', waiter_id: 'staff', status: 'OPEN', order_count: 2 }] },
      tasks: { duty: [{ user_id: 'staff' }], requests: [], deliveries: [], timings: { PENDING_WARN_SECONDS: 90 },
        pending_visits: width === 320 ? [
          { ...pending, visit_id: '1', table_label: 'Left Most', waiter_id: 'staff' },
          { ...pending, visit_id: '2', table_label: 'T2', waiter_id: null },
        ] : [] },
    })
    await page.goto('/staff/waiter')
    const view = page.getByTestId('waiter-view')
    await expect(view.locator('.waiter-chips')).toContainText('Dining')
    if (width === 320) {
      await expect(view.getByTestId('pending-visit')).toHaveCount(2)
    } else {
      await expect(view.getByText('No pending tasks')).toBeVisible()
      await expect(view.locator('.waiter-title')).toHaveCount(0)
    }
    expect(await view.locator('.waiter-head').evaluate(el => el.clientHeight)).toBeLessThan(60)
    expect(await view.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await view.getByRole('tab', { name: 'Tables' }).click()
    await expect(view.getByTestId('my-tables')).toContainText('Left Most')
  })
}

test('waiters see kitchen progress only for their current visits', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 })
  const line = { visit_id: 'current', table_label: 'Left Most', table_id: '1', order_id: 'order',
    display_ref: 'A1', variant_name: 'Regular', queued_qty: 1, preparing_qty: 0, ready_qty: 0 }
  await mockWaiter(page, {
    tables: { tables: [{ id: '1', label: 'Left Most', waiter_id: 'staff', visit_id: 'current', status: 'OPEN', order_count: 1 }] },
    tasks: { duty: [{ user_id: 'staff' }], requests: [], deliveries: [], pending_visits: [] },
    queue: { lines: [
      { ...line, line_id: 'a', item_name: 'Mixed Salad Bowl' },
      { ...line, line_id: 'b', item_name: 'Avocado and Chickpea Salad', queued_qty: 0, preparing_qty: 1 },
      { ...line, line_id: 'c', item_name: 'Tea', queued_qty: 0, ready_qty: 1 },
      { ...line, line_id: 'd', item_name: 'Coffee', visit_id: 'other', order_id: 'other' },
    ] },
  })
  await page.goto('/staff/waiter')
  const card = page.locator('.waiter-progress')
  await expect(card).toHaveCount(1)
  await expect(card).toContainText('Mixed Salad Bowl')
  await expect(card).toContainText('1 queued')
  await expect(card).toContainText('1 preparing')
  await expect(card).not.toContainText(/Tea|Coffee/)
  await expect(page.getByText('No pending tasks')).toHaveCount(0)
  expect(await card.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
})
