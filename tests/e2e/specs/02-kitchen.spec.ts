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
  const seen = ticket('T1').getByRole('button', { name: /Mark .* as seen/ })
  await seen.click()
  await expect(seen).toHaveCount(0)
  await expect(ticket('T1').locator('.kds-item')).toContainText('Paneer Tikka')
  await expect(ticket('T1').locator('.kds-note')).toHaveText('No onion, allergy')
  await expect(ticket('T1').locator('.kds-table')).toHaveCSS('font-size', '24px')
  await expect(ticket('T1').locator('.kds-qty')).toHaveCSS('font-size', '22px')
  await expect(ticket('T1').locator('.kds-item')).toHaveCSS('font-size', '18px')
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
  await expect(ticket('T2').locator('.kds-stage')).toHaveText('1 to start · 2 cooking')
  await expect(kitchen.getByTestId('nav-kitchen').locator('b')).toHaveText('1')
  const filters = kitchen.getByRole('group', { name: 'Filter kitchen tickets' })
  for (const name of ['Cooking', 'To start', 'All tickets']) {
    const filter = filters.getByRole('button', { name: new RegExp(name) })
    await filter.click()
    await expect(filter).toHaveAttribute('aria-pressed', 'true')
    await expect(ticket('T2')).toBeVisible()
  }
  const sound = kitchen.getByRole('button', { name: /new-order sound/ })
  const enabled = await sound.getAttribute('aria-pressed')
  await sound.click()
  await expect(sound).not.toHaveAttribute('aria-pressed', enabled!)
  await sound.click()
  await expect(sound).toHaveAttribute('aria-pressed', enabled!)
})

test('a new order sounds once, and the display works on a phone with thumb-sized controls', async ({ browser }) => {
  // A fresh display keeps the sound test independent of the one-second alert grouping window.
  kitchen = await staffPage(browser, tenant, 'kitchen')
  await expect(ticket('T2')).toBeVisible()
  await expect(kitchen.getByTestId('stream-status')).toHaveText('Live')
  await kitchen.getByRole('button', { name: /All tickets/ }).click()  // a tap unlocks sound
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

test('long table labels and dish names wrap inside a compact ticket on desktop and narrow phones', async () => {
  const label = 'E2E-IPHSM-Long-Table-Label';
  await kitchen.route('**/api/v1/staff/outlets/*/queue', async route => {
    const response = await route.fetch()
    const data = await response.json()
    await route.fulfill({ response, json: { ...data, lines: data.lines.map((line: Record<string, unknown>) => ({
      ...line, table_label: label, item_name: 'Roasted vegetables with a very long seasonal dish name',
    })) } })
  })
  await kitchen.reload()
  const card = kitchen.getByTestId('ticket').first()
  await expect(card.locator('.kds-table')).toHaveText(label)
  for (const width of [1280, 768, 390, 320]) {
    await kitchen.setViewportSize({ width, height: 844 })
    await expectNoSidewaysScroll(kitchen)
    for (const selector of ['.kds-table', '.kds-ref', '.kds-item', '.kds-age']) {
      const contained = await card.locator(selector).first().evaluate(element => {
        const bounds = element.getBoundingClientRect()
        const parent = element.closest('[data-testid="ticket"]')!.getBoundingClientRect()
        return bounds.left >= parent.left && bounds.right <= parent.right && element.scrollWidth <= element.clientWidth + 1
      })
      expect(contained).toBe(true)
    }
    await expectTapTarget(card.getByTestId('ticket-line'))
    await expectTapTarget(card.getByTestId('ticket-all'))
    await expect(kitchen.locator('.staff-topbar h1')).toHaveCSS('font-family', await card.locator('.kds-item').evaluate(e => getComputedStyle(e).fontFamily))
  }
})
