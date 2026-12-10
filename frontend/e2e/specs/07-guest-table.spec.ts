import { expect, test, type Page } from '@playwright/test'
import { allowOn, call, closeAll, expectNoProblems, expectTapTarget, goOnDuty, guestPage, orderByApi, seedTenant, setGate, staffPage, tableOf, expectFullText, expectNoSidewaysScroll, expectTapTargets, leave, orderOnScreen, type Tenant } from '../support/world'

// The tests of this file build on one restaurant and on each other's pages: after a failure the
// rest are skipped, not run against a fresh, empty restaurant.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let owner: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  owner = await staffPage(browser, tenant, 'owner')
  waiter = await staffPage(browser, tenant, 'waiter')
  await goOnDuty(waiter, tenant, ['T1'])
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const requests = async () => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tasks`)).json()).requests
const visitOf = async (label: string) => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((table: { label: string }) => table.label === label).visit_id
const ourTable = (guest: Page) => guest.locator('.mobile-nav button').nth(1).click()

test('one tap calls the waiter; the guest sees the waiter\'s first name once they have answered', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')   // has only scanned
  await expectTapTarget(guest.getByTestId('call-waiter'))
  await expectTapTarget(guest.locator('.header-cart'))
  await guest.getByTestId('call-waiter').click()
  await expect(guest.getByTestId('call-status')).toHaveText('We\'ve told the team')
  await expectTapTargets(guest.getByTestId('call-sheet'), 'button')   // Close, the four chips, Add note
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Water' }).click()
  await expect.poll(async () => (await requests())[0]?.reasons).toEqual(['WATER'])
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Close' }).click()
  await expect(guest.locator('body')).not.toContainText('on the way')   // nothing is promised before someone answers
  // 390 px, a two-word restaurant name ("E2E Kitchen"), the table and the basket: the pill still
  // says all of it, is thumb-sized, and nothing is pushed off the screen.
  await expectFullText(guest.locator('[data-testid="call-status"] span'))
  await expectTapTarget(guest.getByTestId('call-status'))
  await expectTapTarget(guest.locator('.header-cart'))
  await expectNoSidewaysScroll(guest)

  const request = (await requests())[0]
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/claim`)).status()).toBe(200)
  await expect(guest.getByTestId('call-status')).toHaveText('Ravi is on the way', { timeout: 5_000 })
  await expectFullText(guest.locator('[data-testid="call-status"] span'))
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/resolve`)).status()).toBe(200)
  await expect(guest.getByTestId('call-waiter')).toBeVisible({ timeout: 5_000 })
})

test('two phones at one table see the same orders, each marking its own, and the team\'s order is marked too', async ({ browser }) => {
  const first = await guestPage(browser, tenant, 'T2')
  const second = await guestPage(browser, tenant, 'T2')
  const elsewhere = await guestPage(browser, tenant, 'T6')
  for (const phone of [first, second, elsewhere]) await ourTable(phone)
  await orderByApi(first, tenant, { dish: 'Paneer Tikka', notes: 'Extra chutney' })
  // Both phones scanned while the table had no visit. Until a phone knows of one it asks every 15
  // seconds (design, "what changes": the stream is scoped to a visit when it opens), so the first
  // order may take that long to show on a phone that did not place it through its own screen.
  for (const phone of [first, second]) await expect(phone.getByTestId('order-card')).toHaveCount(1, { timeout: 20_000 })
  // From here both phones know the visit, and what happens at the table is pushed to them.
  expect((await call(owner, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T2').id}/orders`, {
    lines: [{ offering_id: (await offering(first, 'Lime Soda')).offering_id, quantity: 1, expected_version: 1, expected_price_paise: 9000, option_ids: [], notes: '' }],
  }, { 'Idempotency-Key': `team-order-${Date.now()}` })).status()).toBe(201)
  for (const phone of [first, second]) {
    await expect(phone.getByTestId('order-card')).toHaveCount(2, { timeout: 5_000 })
    await expect(phone.getByTestId('order-card').first()).toContainText('Extra chutney')   // notes are visible to the table
    await expect(phone.getByTestId('tag-team')).toHaveCount(1)
    await expect(phone.getByTestId('table-subtotal')).toContainText('₹410')
  }
  await expect(first.getByTestId('tag-this-phone')).toHaveCount(1)
  await expect(second.getByTestId('tag-this-phone')).toHaveCount(0)
  await expectTapTargets(first.getByTestId('table-orders'), 'button')
  await expectNoSidewaysScroll(first)

  // A phone at another table sees none of it: not on its screen, not in what the API gives it.
  await elsewhere.reload()
  await elsewhere.waitForSelector('.dish-card')
  await ourTable(elsewhere)
  await expect(elsewhere.locator('.orders-page')).toContainText('No orders yet')
  await expect(elsewhere.getByTestId('order-card')).toHaveCount(0)
  const theirs = await (await elsewhere.request.get('/api/v1/table')).text()
  expect(JSON.parse(theirs)).toMatchObject({ table_label: 'T6', visit: null, orders: [], requests: [] })
  for (const leaked of ['Paneer Tikka', 'Lime Soda', 'Extra chutney', 'T2']) expect(theirs).not.toContain(leaked)
  expect((await (await elsewhere.request.get('/api/v1/orders')).json()).orders).toEqual([])
})

async function offering(guest: Page, dish: string) {
  const menu = await (await guest.request.get(`/api/v1/outlets/${tenant.outlet_id}/menu`)).json()
  return menu.categories.flatMap((category: { items: { name: string; variants: { offering_id: string }[] }[] }) => category.items).find((item: { name: string }) => item.name === dish).variants[0]
}

test('under "confirm the first order" the guest waits, is told when the table is accepted, and when it is rejected', async ({ browser }) => {
  await setGate(owner, tenant, 'ACCEPT_FIRST_ORDER')
  // Both guests order on their own screens. An order made behind the page's back (through the API)
  // would reach a phone that knows of no visit only with its next 15 second poll.
  const accepted = await guestPage(browser, tenant, 'T3')
  await orderOnScreen(accepted, 'Paneer Tikka')
  await ourTable(accepted)
  await expect(accepted.getByTestId('pending-banner')).toContainText('Waiting for the team to confirm your table')
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Waiting')
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T3')}/accept`)).status()).toBe(200)
  await expect(accepted.getByTestId('pending-banner')).toHaveCount(0, { timeout: 5_000 })
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Received')

  const rejected = await guestPage(browser, tenant, 'T4')
  await orderOnScreen(rejected, 'Paneer Tikka')
  await ourTable(rejected)
  await expect(rejected.getByTestId('pending-banner')).toBeVisible()   // this phone knows it is waiting to be confirmed
  allowOn(rejected, /^401 GET \/api\/v1\/(table|events\/stream)$/)   // the rejection ends its access: that is how it finds out
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T4')}/void`, { reason: 'Nobody at the table' })).status()).toBe(200)
  await expect(rejected.getByTestId('access-ended')).toContainText('The team could not confirm this table', { timeout: 20_000 })
  await leave(rejected)
  await setGate(owner, tenant, 'NONE')
})

test('a guest whose table the team releases is told the table was cleared, not that it could not be confirmed', async ({ browser }) => {
  const table = tableOf(tenant, 'T5')
  expect((await call(owner, 'POST', `/api/v1/staff/tables/${table.id}/open`)).status()).toBe(201)   // seated by the team
  const guest = await guestPage(browser, tenant, 'T5')
  // The phone has seen its table, confirmed and with nothing on it. (A response the reload cuts
  // off cannot be read; the one the reloaded page gets can.)
  let seen = ''
  guest.on('response', response => {
    if (response.url().endsWith('/api/v1/table') && response.status() === 200) response.json().then(view => { seen = view.visit?.status || 'none' }, () => {})
  })
  await guest.reload()
  await expect.poll(() => seen).toBe('OPEN')
  await guest.locator('.dish-card').first().waitFor()
  allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream)$/)   // the release ends its access: that is how it finds out
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T5')}/void`, {})).status()).toBe(200)
  await expect(guest.getByTestId('access-ended')).toHaveText('This table was cleared. Scan the table code again to start a new order.', { timeout: 20_000 })
  await leave(guest)
})

test('under "team opens the table" the basket waits on the phone and the button asks the team', async ({ browser }) => {
  await setGate(owner, tenant, 'STAFF_OPENS')
  const guest = await guestPage(browser, tenant, 'T5')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  await expect(guest.locator('.cart-sheet .checkout-button')).toContainText('Ask the team to open your table')
  await guest.locator('.cart-sheet .checkout-button').click()
  await expect(guest.getByTestId('call-status')).toBeVisible()
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T5')}/accept`)).status()).toBe(200)
  await guest.locator('.floating-cart button').click()
  await expect(guest.locator('.cart-sheet .checkout-button')).toContainText('Place order', { timeout: 5_000 })
  await expect(guest.locator('.cart-sheet .cart-line')).toHaveCount(1)   // the basket was kept
  await guest.locator('.cart-sheet .checkout-button').click()
  await expect(guest.getByTestId('order-card')).toHaveCount(1)
  await setGate(owner, tenant, 'NONE')
})

test('a moved party is told its new table and keeps ordering without scanning again', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T6')
  await orderOnScreen(guest, 'Paneer Tikka')   // on its own screen: the phone knows its visit, so the move is pushed to it
  await expect(guest.getByTestId('order-card')).toHaveCount(1)
  await expect(guest.locator('.table-pill')).toContainText('T6')
  // A table in use is refused. The team seats T1 here (200 if an earlier test already did), so this
  // test does not lean on what another one left behind.
  expect([200, 201]).toContain((await call(owner, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T1').id}/open`)).status())
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: tableOf(tenant, 'T1').id })).status()).toBe(409)
  const free = tableOf(tenant, 'T4')   // free: never used, or its visit was rejected above
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: free.id })).status()).toBe(200)
  await expect(guest.locator('.table-pill')).toContainText('T4', { timeout: 5_000 })
  await expect(guest.locator('.service-message')).toContainText('You are now at T4.')
  const again = await orderByApi(guest, tenant)
  expect(again.display_ref).toMatch(/^T4-/)
})
