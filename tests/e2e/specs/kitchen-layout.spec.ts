import { expect, test } from '@playwright/test'
import { mockWaiter } from '../support/mockWaiter'

for (const width of [320, 393, 1414]) {
  test(`kitchen panels fit at ${width}px and keep requests with the dish`, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 })
    const time = new Date().toISOString()
    const base = { table_label: 'Left Most', order_id: 'order', display_ref: 'Left Most-1-1',
      released_at: time, variant_name: 'Regular', queued_qty: 1, preparing_qty: 0, ready_qty: 0,
      modifiers: [], estimate_max_minutes: 10 }
    const lines = [
      { ...base, line_id: 'a', item_name: 'Mixed Salad Bowl', notes: 'Extra sauce' },
      { ...base, line_id: 'b', item_name: 'Avocado and Chickpea Salad', notes: 'No onion, allergy' },
    ]
    const multiple = width !== 393
    if (multiple) lines.push({ ...lines[0], line_id: 'c', order_id: 'second', table_label: 'Entrance',
      display_ref: 'Entrance-1-1', queued_qty: 0, preparing_qty: 2 })
    await mockWaiter(page, {
      outlets: { outlets: [{ id: 'local', brand_name: 'Local Restaurant', name: 'Hyderabad', roles: ['KITCHEN'] }] },
      progress: { moved: [{ line_id: 'a', revision: 2 }] }, undo: {}, csrf: { csrf_token: 'test' },
      queue: { lines }, tasks: { timings: {}, deliveries: multiple ? [
        { id: 'pass', table_label: 'T3', created_at: time, lines: [{ ready_qty: 1, item_name: 'Coffee' }] },
      ] : [] },
    })
    await page.goto('/staff/kitchen')
    const board = page.getByTestId('kitchen-view')
    await expect(board.getByTestId('ticket')).toHaveCount(multiple ? 2 : 1)
    await expect(board.getByTestId('pass')).toHaveCount(multiple ? 1 : 0)
    await expect(board.locator('.kds-lines li').filter({ hasText: 'Avocado' }).locator('.kds-note')).toHaveText('No onion, allergy')
    if (width !== 320) await page.getByRole('button', { name: 'Use light mode' }).click()
    if (process.env.KDS_SCREENSHOTS) await page.screenshot({ path: '/tmp/kitchen-'+width+'.png', animations: 'disabled' })
    const undo = board.getByRole('button', { name: 'Undo', exact: true })
    await expect(undo).toHaveCount(0)
    await board.getByTestId('ticket-all').first().click()
    await expect(board.locator('.kds-head').getByRole('button', { name: 'Undo' })).toBeVisible()
    const overflow = await board.locator('.kds-head, .kds-filters, .kds-ticket, .kds-line, .kds-pass').evaluateAll(
      els => els.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className))
    expect(overflow).toEqual([])
    await undo.click()
    await expect(undo).toHaveCount(0)
    await board.getByRole('button', { name: /Cooking/ }).click()
    await expect(board.getByTestId('ticket')).toHaveCount(multiple ? 1 : 0)
  })
}
