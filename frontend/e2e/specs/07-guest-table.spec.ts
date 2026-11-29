import { expect, test, type Page } from '@playwright/test'
import { call, expectTapTarget, goOnDuty, guestPage, orderByApi, problems, seedTenant, setGate, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
let owner: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  owner = await staffPage(browser, tenant, 'owner')
  waiter = await staffPage(browser, tenant, 'waiter')
  await goOnDuty(waiter, tenant, ['T1'])
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const requests = async () => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tasks`)).json()).requests
const visitOf = async (label: string) => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((table: { label: string }) => table.label === label).visit_id
const ourTable = (guest: Page) => guest.locator('.mobile-nav button').nth(1).click()

test('one tap calls the waiter; the guest sees the waiter\'s first name once they have answered', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')   // has only scanned
  await expectTapTarget(guest.getByTestId('call-waiter'))
  await guest.getByTestId('call-waiter').click()
  await expect(guest.getByTestId('call-status')).toHaveText('We\'ve told the team')
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Water' }).click()
  await expect.poll(async () => (await requests())[0]?.reasons).toEqual(['WATER'])
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Close' }).click()
  await expect(guest.locator('body')).not.toContainText('on their way')   // nothing is promised before someone answers

  const request = (await requests())[0]
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/claim`)).status()).toBe(200)
  await expect(guest.getByTestId('call-status')).toHaveText('Ravi is on the way', { timeout: 5_000 })
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/resolve`)).status()).toBe(200)
  await expect(guest.getByTestId('call-waiter')).toBeVisible({ timeout: 5_000 })
})

test('two phones at one table see the same orders, each marking its own, and the team\'s order is marked too', async ({ browser }) => {
  const first = await guestPage(browser, tenant, 'T2')
  const second = await guestPage(browser, tenant, 'T2')
  await orderByApi(first, tenant, { dish: 'Paneer Tikka', notes: 'Extra chutney' })
  expect((await call(owner, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T2').id}/orders`, {
    lines: [{ offering_id: (await offering(first, 'Lime Soda')).offering_id, quantity: 1, expected_version: 1, expected_price_paise: 9000, option_ids: [], notes: '' }],
  }, { 'Idempotency-Key': `team-order-${Date.now()}` })).status()).toBe(201)
  for (const phone of [first, second]) {
    await ourTable(phone)
    await expect(phone.getByTestId('order-card')).toHaveCount(2, { timeout: 5_000 })
    await expect(phone.getByTestId('order-card').first()).toContainText('Extra chutney')   // notes are visible to the table
    await expect(phone.getByTestId('tag-team')).toHaveCount(1)
    await expect(phone.getByTestId('table-subtotal')).toContainText('₹410')
  }
  await expect(first.getByTestId('tag-this-phone')).toHaveCount(1)
  await expect(second.getByTestId('tag-this-phone')).toHaveCount(0)
})

async function offering(guest: Page, dish: string) {
  const menu = await (await guest.request.get(`/api/v1/outlets/${tenant.outlet_id}/menu`)).json()
  return menu.categories.flatMap((category: { items: { name: string; variants: { offering_id: string }[] }[] }) => category.items).find((item: { name: string }) => item.name === dish).variants[0]
}

test('under "confirm the first order" the guest waits, is told when the table is accepted, and when it is rejected', async ({ browser }) => {
  await setGate(owner, tenant, 'ACCEPT_FIRST_ORDER')
  const accepted = await guestPage(browser, tenant, 'T3')
  await orderByApi(accepted, tenant)
  await ourTable(accepted)
  await expect(accepted.getByTestId('pending-banner')).toContainText('Waiting for the team to confirm your table')
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Waiting')
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T3')}/accept`)).status()).toBe(200)
  await expect(accepted.getByTestId('pending-banner')).toHaveCount(0, { timeout: 5_000 })
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Received')

  const rejected = await guestPage(browser, tenant, 'T4')
  await orderByApi(rejected, tenant)
  await ourTable(rejected)
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T4')}/void`, { reason: 'Nobody at the table' })).status()).toBe(200)
  await expect(rejected.getByTestId('access-ended')).toContainText('The team could not confirm this table', { timeout: 20_000 })
  await setGate(owner, tenant, 'NONE')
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
  await orderByApi(guest, tenant)
  await expect(guest.locator('.table-pill')).toContainText('T6')
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: tableOf(tenant, 'T1').id })).status()).toBe(409)   // T1 is in use
  const free = tableOf(tenant, 'T4')   // its visit was rejected above
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: free.id })).status()).toBe(200)
  await expect(guest.locator('.table-pill')).toContainText('T4', { timeout: 5_000 })
  await expect(guest.locator('.service-message')).toContainText('You are now at T4.')
  const again = await orderByApi(guest, tenant)
  expect(again.display_ref).toMatch(/^T4-/)
})
