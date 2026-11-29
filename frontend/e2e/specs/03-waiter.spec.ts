import { expect, test, type Page } from '@playwright/test'
import { PHONE, beeps, call, expectNoSidewaysScroll, expectTapTarget, guestPage, makeReady, openView, orderByApi, problems, seedTenant, setGate, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
let waiter: Page   // Ravi, on a phone
let owner: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  owner = await staffPage(browser, tenant, 'owner')
  await openView(waiter, 'Waiter')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const now = () => waiter.getByTestId('now-list')
const grabs = () => waiter.getByTestId('grab-list')

test('off duty the waiter sees only the switch; on duty they take their tables', async () => {
  await expect(waiter.getByTestId('off-duty')).toHaveText('Go on duty to receive tasks.')
  await expectTapTarget(waiter.getByTestId('duty-switch'))
  await waiter.getByTestId('duty-switch').click()
  await expect(waiter.getByTestId('duty-switch')).toHaveAttribute('aria-checked', 'true')
  await waiter.getByTestId('edit-tables').click()
  await waiter.locator('.table-checklist label', { hasText: 'T1' }).click()
  await expect(waiter.locator('.table-checklist label', { hasText: 'T1' })).toContainText('Yours')
  await waiter.getByRole('button', { name: 'Done' }).click()
  await expect(waiter.locator('.waiter-chips')).toContainText('T1')
  await expectNoSidewaysScroll(waiter)
})

test('a call from the waiter\'s table: On my way, then Done, and the guest is told a first name only', async ({ browser }) => {
  await waiter.locator('.waiter-head h2').click()  // a tap unlocks sound
  const before = await beeps(waiter)
  const guest = await guestPage(browser, tenant, 'T1')
  expect((await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER', reasons: ['WATER'] })).status()).toBe(201)

  const card = now().getByTestId('task-call')
  await expect(card).toBeVisible({ timeout: 5_000 })
  await expect(card).toContainText('T1')
  await expect(card).toContainText('Call: Water')
  await expect.poll(() => beeps(waiter)).toBe(before + 2)
  await expectTapTarget(card.getByTestId('task-claim'), 48)
  await expect(card.getByTestId('task-claim')).toHaveText('On my way')
  await card.getByTestId('task-claim').click()

  await expect(card.getByTestId('task-done')).toHaveText('Done')
  const told = await (await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })).json()
  expect(told.acknowledged_name).toBe('Ravi')
  expect(JSON.stringify(told)).not.toContain('Kumar')
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
})

test('a call from a table with no waiter is up for grabs, and Can\'t do it hands it back', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T2')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  const open = grabs().getByTestId('task-call')
  await expect(open).toContainText('T2', { timeout: 5_000 })
  await open.getByTestId('task-take').click()
  const mine = now().getByTestId('task-call')
  await expect(mine.getByTestId('task-done')).toBeVisible()
  await mine.getByTestId('task-release').click()
  await expect(grabs().getByTestId('task-call')).toContainText('T2')
  await grabs().getByTestId('task-take').click()
  await now().getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
})

test('ready food becomes one delivery: Got it, then Served', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { quantity: 2 })
  await makeReady(owner, order)
  const card = now().getByTestId('task-delivery')
  await expect(card).toContainText('Deliver', { timeout: 5_000 })
  await expect(card).toContainText('2 × Paneer Tikka')
  await expect(card.getByTestId('task-claim')).toHaveText('Got it')
  await card.getByTestId('task-claim').click()
  await expect(card.getByTestId('task-done')).toHaveText('Served')
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-delivery')).toHaveCount(0)
  const table = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((entry: { label: string }) => entry.label === 'T1')
  expect(table.ready_units).toBe(0)
})

test('a table waiting to be confirmed is accepted from the waiter\'s phone, or rejected with a reason', async ({ browser }) => {
  await setGate(owner, tenant, 'ACCEPT_FIRST_ORDER')
  const first = await guestPage(browser, tenant, 'T3')
  await orderByApi(first, tenant, { notes: 'Window seat' })
  const pending = grabs().getByTestId('pending-visit')   // nobody's table: anyone on duty may confirm it
  await expect(pending).toContainText('T3', { timeout: 5_000 })
  await expect(pending).toContainText('Window seat')
  await expectTapTarget(pending.getByTestId('pending-accept'), 48)
  await pending.getByTestId('pending-accept').click()
  await expect(grabs().getByTestId('pending-visit')).toHaveCount(0)

  const second = await guestPage(browser, tenant, 'T4')
  await orderByApi(second, tenant)
  await grabs().getByTestId('pending-reject').click()
  await waiter.getByRole('button', { name: 'Nobody at the table' }).click()
  await expect(grabs().getByTestId('pending-visit')).toHaveCount(0)
  expect((await second.request.get('/api/v1/table')).status()).toBe(401)   // their phone must scan again
  await setGate(owner, tenant, 'NONE')
})

test('the table sheet opens, seats and releases a table', async () => {
  await waiter.getByTestId('edit-tables').click()
  await waiter.locator('.table-checklist label', { hasText: 'T5' }).click()
  await waiter.getByRole('button', { name: 'Done' }).click()
  await waiter.locator('.waiter-chips button', { hasText: 'T5' }).click()
  const sheet = waiter.getByTestId('table-sheet')
  await expect(sheet.getByTestId('table-state')).toContainText('Free')
  await expectTapTarget(sheet.getByTestId('open-table'), 48)
  await sheet.getByTestId('open-table').click()
  await expect(sheet.getByTestId('table-state')).toContainText('Seated')
  waiter.once('dialog', dialog => void dialog.accept())
  await sheet.getByTestId('release-table').click()
  await expect(waiter.getByTestId('table-sheet')).toHaveCount(0)
  const tables = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables
  expect(tables.find((entry: { id: string }) => entry.id === tableOf(tenant, 'T5').id).visit_id).toBeNull()
})
