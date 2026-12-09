import { expect, test, type Page } from '@playwright/test'
import { PHONE, beeps, closeAll, expectNoProblems, expectNoSidewaysScroll, expectTapTarget, guestPage, openView, orderByApi, seedTenant, staffPage, expectTapTargets, type Tenant } from '../support/world'

// The tests of this file build on one restaurant and on each other's pages: after a failure the
// rest are skipped, not run against a fresh, empty restaurant.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let kitchen: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const ticket = (label: string) => kitchen.getByTestId('ticket').filter({ has: kitchen.locator('.kds-table', { hasText: label }) })

test('a ticket shows the table, quantity, dish and note large enough to read from the stove', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')
  await orderByApi(guest, tenant, { quantity: 2, notes: 'No onion, allergy' })
  await expect(ticket('T1')).toBeVisible({ timeout: 5_000 })
  await expect(ticket('T1').locator('.kds-qty')).toHaveText('2')
  await expect(ticket('T1').locator('.kds-item')).toContainText('Paneer Tikka')
  await expect(ticket('T1').locator('.kds-note')).toHaveText('No onion, allergy')
  await expect(ticket('T1').locator('.kds-table')).toHaveCSS('font-size', '40px')
  await expect(ticket('T1').locator('.kds-qty')).toHaveCSS('font-size', '28px')
  await expect(ticket('T1').locator('.kds-item')).toHaveCSS('font-size', '22px')
  await expect(kitchen.getByTestId('stream-status')).toHaveText('Live')
})

test('a mis-tap is undone from the snackbar, and the ticket buttons move the whole order', async () => {
  const line = ticket('T1').getByTestId('ticket-line')
  await line.click()
  await expect(line.locator('.kds-stage')).toHaveText('2 cooking')
  await kitchen.getByTestId('undo-bar').getByRole('button', { name: 'Undo' }).click()
  await expect(line.locator('.kds-stage')).toHaveText('2 to start')

  await ticket('T1').getByTestId('ticket-all').click()   // Start all
  await expect(ticket('T1').getByTestId('ticket-all')).toHaveText('All ready')
  await ticket('T1').getByTestId('ticket-all').click()
  await expect(ticket('T1')).toHaveCount(0)               // nothing left to cook: it is at the pass
  await expect(kitchen.getByTestId('pass')).toContainText('T1')
  await expect(kitchen.getByTestId('pass')).toContainText('No runner')
})

test('part of a line can be moved with the stepper', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T2')
  await orderByApi(guest, tenant, { quantity: 3 })
  await ticket('T2').getByRole('button', { name: /Move only some of/ }).click()
  await kitchen.getByRole('button', { name: 'One more' }).click()
  await expect(kitchen.getByTestId('partial-amount')).toHaveText('2')
  await kitchen.getByRole('button', { name: 'Start 2' }).click()
  await expect(ticket('T2').locator('.kds-stage')).toHaveText('1 to start')
})

test('a new order sounds once, and the display works on a phone with thumb-sized controls', async ({ browser }) => {
  // A fresh display keeps the sound test independent of the one-second alert grouping window.
  kitchen = await staffPage(browser, tenant, 'kitchen')
  await expect(ticket('T2')).toBeVisible()
  await expect(kitchen.getByTestId('stream-status')).toHaveText('Live')
  await kitchen.locator('.kds-head h2').click()  // a tap unlocks sound
  const before = await beeps(kitchen)
  const guest = await guestPage(browser, tenant, 'T3')
  await orderByApi(guest, tenant)
  await expect(ticket('T3')).toBeVisible({ timeout: 5_000 })
  await expect.poll(() => beeps(kitchen)).toBe(before + 2)

  await kitchen.setViewportSize(PHONE)
  await expectTapTarget(ticket('T3').getByTestId('ticket-line'))
  await expectTapTarget(ticket('T3').getByTestId('ticket-all'))
  await expectTapTarget(kitchen.getByRole('button', { name: /new-order sound/ }))
  await expectTapTargets(kitchen, '[data-testid="kitchen-view"] button')
  await expectNoSidewaysScroll(kitchen)
})
