import { expect, test, type Page } from '@playwright/test'
import { PHONE, allowOn, beeps, call, closeAll, expectNoProblems, expectNoSidewaysScroll, expectSwitchPosition, expectTapTarget, goOnDuty, guestPage, makeReady, openView, orderByApi, seedTenant, setGate, staffPage, tableOf, expectTapTargets, timed, leave, orderOnScreen, type Tenant } from '../support/world'

// The tests of this file build on one restaurant and on each other's pages: after a failure the
// rest are skipped, not run against a fresh, empty restaurant.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let waiter: Page   // Ravi, on a phone
let owner: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  owner = await staffPage(browser, tenant, 'owner')
  await openView(waiter, 'Waiter')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const now = () => waiter.getByTestId('now-list')
const grabs = () => waiter.getByTestId('grab-list')

test('off duty the waiter sees only the switch; on duty they take their tables', async () => {
  await expect(waiter.getByTestId('off-duty')).toHaveText('Go on duty to receive tasks.')
  await expectSwitchPosition(waiter.getByTestId('duty-switch'), false)
  await waiter.getByTestId('duty-switch').click()
  await expectSwitchPosition(waiter.getByTestId('duty-switch'), true)
  await waiter.getByTestId('edit-tables').click()
  await waiter.locator('.table-checklist label', { hasText: 'T1' }).click()
  await expect(waiter.locator('.table-checklist label', { hasText: 'T1' })).toContainText('Yours')
  await waiter.getByRole('button', { name: 'Done' }).click()
  await expect(waiter.locator('.waiter-chips')).toContainText('T1')
  await expectNoSidewaysScroll(waiter)
})

test('a call from the waiter\'s table: On my way, then Done, and the guest is told a first name only', async ({ browser }) => {
  await waiter.getByRole('tab', { name: /Tasks/ }).click()  // a tap unlocks sound
  const before = await beeps(waiter)
  const guest = await guestPage(browser, tenant, 'T1')   // has only scanned: nothing ordered
  await guest.getByTestId('call-waiter').click()
  const card = now().getByTestId('task-call')
  await timed('guest taps Call waiter -> card on the waiter\'s phone', () => expect(card).toBeVisible({ timeout: 5_000 }))
  await expect(card).toContainText('T1')
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Water' }).click()
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Close' }).click()
  await expect(guest.getByTestId('call-status')).toHaveText('We\'ve told the team')
  await expect(card).toContainText('Call: Water')
  await expect.poll(() => beeps(waiter)).toBe(before + 2)
  await expectTapTarget(card.getByTestId('task-claim'), 48)
  await expect(card.getByTestId('task-claim')).toHaveText('On my way')
  await card.getByTestId('task-claim').click()
  await timed('waiter taps On my way -> the guest reads the waiter\'s name', () => expect(guest.getByTestId('call-status')).toHaveText('Ravi is on the way', { timeout: 5_000 }))

  await expect(card.getByTestId('task-done')).toHaveText('Done')
  await expectTapTargets(waiter, '[data-testid="waiter-view"] button')   // the switch, tabs, Edit, the table chips, Done, Can't do it
  const told = await (await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })).json()
  expect(told.acknowledged_name).toBe('Ravi')
  expect(JSON.stringify(told)).not.toContain('Kumar')
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
  await expect(guest.getByTestId('call-waiter')).toBeVisible({ timeout: 5_000 })   // the pill is gone: the button is back
})

test('a call from a table with no waiter is up for grabs, and Can\'t do it hands it back', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T2')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  const open = grabs().getByTestId('task-call')
  await expect(open).toContainText('T2', { timeout: 5_000 })
  await expectTapTargets(grabs(), 'button')
  await open.getByTestId('task-take').click()
  const mine = now().getByTestId('task-call')
  await expect(mine.getByTestId('task-done')).toBeVisible()
  await mine.getByTestId('task-release').click()
  await expect(grabs().getByTestId('task-call')).toContainText('T2')
  await grabs().getByTestId('task-take').click()
  await now().getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
})

test('a tap that comes second is refused, and the waiter reads why before the card goes', async ({ browser }) => {
  const asha = await staffPage(browser, tenant, 'waiter2', PHONE)
  await goOnDuty(asha, tenant)
  await openView(asha, 'Waiter')
  const guest = await guestPage(browser, tenant, 'T6')   // nobody's table: the call is offered to both
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  const ravis = grabs().getByTestId('task-call').filter({ hasText: 'T6' })
  const ashas = asha.getByTestId('grab-list').getByTestId('task-call').filter({ hasText: 'T6' })
  await expect(ravis).toBeVisible({ timeout: 5_000 })
  await expect(ashas).toBeVisible({ timeout: 5_000 })

  // Asha's screen is held as it is: her next snapshots of the tasks are kept back, so she still
  // sees the call as free after Ravi has taken it.
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  let asked = 0
  asha.on('request', request => { if (request.url().endsWith('/tasks')) asked += 1 })
  await asha.route('**/api/v1/staff/outlets/*/tasks', async route => { await held; await route.continue() })
  await ravis.getByTestId('task-take').click()
  const mine = now().getByTestId('task-call').filter({ hasText: 'T6' })
  await expect(mine.getByTestId('task-done')).toBeVisible()

  allowOn(asha, /^409 POST \/api\/v1\/staff\/service-requests\/[0-9a-f-]+\/claim$/)   // the refusal under test, on her phone only
  const refused = asha.waitForResponse(response => response.url().endsWith('/claim'))
  await ashas.getByTestId('task-take').click()
  expect((await refused).status()).toBe(409)
  expect((await (await refused).json()).code).toBe('TASK_TAKEN')
  release()   // from here the route lets every snapshot through at once
  const message = asha.locator('.staff-toast.error')
  await expect(message).toContainText('Ravi has this one.')
  await expect(asha.getByTestId('grab-list').getByTestId('task-call')).toHaveCount(0)   // the fresh list: it is Ravi's now
  // The message outlives the next background refresh: Ravi finishes the call, Asha's phone is told
  // and refetches, and a second later she can still read why her tap did nothing.
  const before = asked
  await mine.getByTestId('task-done').click()
  await expect.poll(() => asked).toBeGreaterThan(before)
  await asha.waitForTimeout(1_000)
  await expect(message).toContainText('Ravi has this one.')
  await expect(now().getByTestId('task-call')).toHaveCount(0)
  expect((await call(asha, 'PUT', `/api/v1/staff/outlets/${tenant.outlet_id}/duty`, { on_duty: false })).status()).toBe(200)
  await leave(asha)
})

test('the kitchen marks food ready, it becomes one delivery: Got it, then Served, and the guest sees it served', async ({ browser }) => {
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { quantity: 2 })
  await guest.locator('.mobile-nav button').nth(1).click()   // "Our table"
  const status = guest.getByTestId('order-card').locator('.order-status')
  await expect(status).toHaveText('Received', { timeout: 5_000 })

  const ticket = kitchen.getByTestId('ticket').filter({ has: kitchen.locator('.kds-table', { hasText: 'T1' }) })
  await ticket.getByTestId('ticket-all').click()   // Start all
  await expect(ticket.getByTestId('ticket-all')).toHaveText('All ready')
  await expect(status).toHaveText('Being prepared', { timeout: 5_000 })
  await ticket.getByTestId('ticket-all').click()
  const card = now().getByTestId('task-delivery')
  await timed('kitchen taps All ready -> delivery on the waiter\'s phone', () => expect(card).toContainText('Deliver', { timeout: 5_000 }))
  await expect(card).toContainText('2 × Paneer Tikka')
  await expect(status).toHaveText('Ready soon', { timeout: 5_000 })
  await expect(card.getByTestId('task-claim')).toHaveText('Got it')
  await card.getByTestId('task-claim').click()
  await expect(card.getByTestId('task-done')).toHaveText('Served')
  await expectTapTarget(card.getByTestId('task-done'), 48)
  // "Served" says which plates: the lines and quantities this card listed, nothing more.
  const served = waiter.waitForRequest(request => request.url().endsWith('/served'))
  await card.getByTestId('task-done').click()
  expect((await served).postDataJSON()).toEqual({ lines: { [order.lines[0].id]: 2 } })
  await expect(now().getByTestId('task-delivery')).toHaveCount(0)
  await timed('waiter taps Served -> the guest\'s order reads Completed', () => expect(status).toHaveText('Completed', { timeout: 5_000 }))
  await expect(kitchen.getByTestId('pass').filter({ hasText: 'T1' })).toHaveCount(0)   // the section itself goes when nothing waits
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
  await orderOnScreen(second, 'Paneer Tikka')   // through the menu: this phone knows it is waiting to be confirmed
  await expect(second.getByTestId('pending-banner')).toBeVisible()
  await grabs().getByTestId('pending-reject').click()
  await waiter.getByRole('button', { name: 'Nobody at the table' }).click()
  await expect(grabs().getByTestId('pending-visit')).toHaveCount(0)
  expect((await second.request.get('/api/v1/table')).status()).toBe(401)   // their phone must scan again
  // The page of that phone finds out the same way: its next read of the table is refused.
  allowOn(second, /^401 GET \/api\/v1\/(table|events\/stream)$/)
  await expect(second.getByTestId('access-ended')).toContainText('The team could not confirm this table', { timeout: 20_000 })
  await leave(second)
  await setGate(owner, tenant, 'NONE')
})

test('food plated after the waiter read the card is not marked served with it', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')
  const first = await orderByApi(guest, tenant, { dish: 'Veg Biryani' })
  await makeReady(owner, first)
  const card = now().getByTestId('task-delivery')
  await expect(card).toContainText('1 × Veg Biryani', { timeout: 5_000 })
  await card.getByTestId('task-claim').click()
  await expect(card.getByTestId('task-done')).toBeVisible()
  // The waiter is at the table with the biryani. The screen is held as it was (the next snapshot is
  // kept back), a soda is plated, and only then does the tap arrive.
  const tasks = '**/api/v1/staff/outlets/*/tasks'
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  await waiter.route(tasks, async route => {
    await held
    await route.continue()
  })
  try {
    const second = await orderByApi(guest, tenant, { dish: 'Lime Soda' })
    await makeReady(owner, second)
    const served = waiter.waitForResponse(response => response.url().endsWith('/served'))
    await card.getByTestId('task-done').click()
    expect((await served).status()).toBe(200)
    expect((await served).request().postDataJSON()).toEqual({ lines: { [first.lines[0].id]: 1 } })
  } finally {
    release()
    // Let the held requests finish before Playwright removes interception.
    await waiter.unrouteAll({ behavior: 'wait' })
  }
  // The soda is still at the pass, as a new delivery nobody has answered.
  await expect(card).toContainText('1 × Lime Soda', { timeout: 8_000 })
  await expect(card).not.toContainText('Veg Biryani')
  await expect(card.getByTestId('task-claim')).toHaveText('Got it')
  const table = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((entry: { label: string }) => entry.label === 'T1')
  expect(table.ready_units).toBe(1)
  await card.getByTestId('task-claim').click()
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-delivery')).toHaveCount(0)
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
  await expectTapTargets(waiter.locator('.staff-modal'), 'button, select')
  await expectNoSidewaysScroll(waiter)
  await sheet.getByTestId('release-table').click()
  await waiter.getByRole('alertdialog').getByRole('button', { name: 'Release table', exact: true }).click()
  await expect(waiter.getByTestId('table-sheet')).toHaveCount(0)
  const tables = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables
  expect(tables.find((entry: { id: string }) => entry.id === tableOf(tenant, 'T5').id).visit_id).toBeNull()
})

test('Release is offered on a seated table with nothing on order, and not once the table has a live order', async ({ browser }) => {
  await waiter.locator('.waiter-chips button', { hasText: 'T5' }).click()   // free again, still this waiter's table
  const sheet = waiter.getByTestId('table-sheet')
  await sheet.getByTestId('open-table').click()
  await expect(sheet.getByTestId('table-state')).toContainText('Seated')
  await expect(sheet.getByTestId('release-table')).toBeVisible()
  await expectTapTarget(sheet.getByTestId('release-table'))

  const guest = await guestPage(browser, tenant, 'T5')
  await orderByApi(guest, tenant)
  await expect(sheet.getByTestId('table-state')).toContainText('Dining', { timeout: 5_000 })
  await expect(sheet.getByTestId('release-table')).toHaveCount(0)
  // What the button would have been told: the API never releases a table with a live order.
  const table = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((entry: { label: string }) => entry.label === 'T5')
  const refused = await call(owner, 'POST', `/api/v1/staff/visits/${table.visit_id}/void`, { reason: 'Table released' })
  expect(refused.status()).toBe(409)
  expect((await refused.json()).code).toBe('VISIT_HAS_ORDERS')
})
