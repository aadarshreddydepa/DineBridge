import { expect, test, type Page } from '@playwright/test'
import { PHONE, tickets, closeAll, expectNoProblems, expectTapTarget, goOnDuty, guestPage, openView, seedTenant, staffPage, expectNoSidewaysScroll, expectTapTargets, type Tenant } from '../support/world'

// The tests of this file build on one restaurant and on each other's pages: after a failure the
// rest are skipped, not run against a fresh, empty restaurant.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await goOnDuty(waiter, tenant, ['T1'])
  await openView(waiter, 'Waiter')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

test('a waiter enters an order for a table from their phone and it reaches the kitchen and the guests', async ({ browser }) => {
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  const entry = waiter.getByTestId('staff-order')
  await expect(entry.locator('.staff-order-bar')).toContainText('Ordering for T1')
  await expectTapTarget(entry.locator('.dish-card', { hasText: 'Veg Biryani' }).locator('.dish-bottom button'))
  await entry.locator('.dish-card', { hasText: 'Veg Biryani' }).locator('.dish-bottom button').click()
  await entry.locator('.item-sheet textarea').fill('Less spicy')
  await entry.locator('.item-sheet .sheet-action .primary-button').click()
  await expectTapTarget(entry.getByTestId('staff-basket'))
  await expectTapTargets(entry, '.staff-order-bar button')
  await expectNoSidewaysScroll(waiter)
  await entry.getByTestId('staff-basket').click()
  await expectTapTarget(entry.locator('.cart-sheet .checkout-button'))
  await entry.locator('.cart-sheet .checkout-button').click()
  await expect(waiter.getByTestId('staff-order')).toHaveCount(0)
  await expect(waiter.locator('.staff-toast.success')).toContainText('Order T1-1-1 is with the kitchen.')

  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
  await expect(tickets(kitchen)).toContainText('Veg Biryani')
  await expect(tickets(kitchen)).toContainText('Staff order')
  await expect(tickets(kitchen)).toContainText('Less spicy')

  const guest = await guestPage(browser, tenant, 'T1')
  const view = await (await guest.request.get('/api/v1/table')).json()
  expect(view.orders.map((order: { source: string; placed_from_this_phone: boolean }) => [order.source, order.placed_from_this_phone])).toEqual([['STAFF', false]])
})

test('leaving with an unsent basket asks first, and nothing is kept for the next table', async () => {
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  const entry = waiter.getByTestId('staff-order')
  await entry.locator('.dish-card', { hasText: 'Lime Soda' }).locator('.dish-bottom button').click()
  await entry.locator('.item-sheet .sheet-action .primary-button').click()
  await expect(entry.getByTestId('staff-basket')).toContainText('1 ·')
  waiter.once('dialog', dialog => void dialog.accept())
  await entry.getByRole('button', { name: 'Back to the table' }).click()
  await expect(waiter.getByTestId('staff-order')).toHaveCount(0)
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  await expect(waiter.getByTestId('staff-basket')).toBeDisabled()   // a new, empty basket
  await waiter.getByRole('button', { name: 'Back to the table' }).click()
})
