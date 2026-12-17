import { expect, test, type Page } from '@playwright/test'
import { PHONE, call, closeAll, expectNoProblems, expectNoSidewaysScroll, expectTapTarget, goOnDuty, guestPage, openView, seedTenant, staffPage, expectTapTargets, orderOnScreen, setGate, timed, type Tenant } from '../support/world'

// The tests of this file build on one restaurant and on each other's pages: after a failure the
// rest are skipped, not run against a fresh, empty restaurant.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let manager: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  manager = await staffPage(browser, tenant, 'manager')
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await openView(manager, 'Floor')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const tile = (label: string) => manager.getByTestId('floor-tile').filter({ has: manager.locator('strong', { hasText: new RegExp(`^${label}$`) }) })
const config = async () => (await manager.request.get(`/api/v1/outlets/${tenant.outlet_id}/config`)).json()

test('an unassigned call shows on the tile and in Needs attention, and the manager gives it to someone on duty', async ({ browser }) => {
  await expect(tile('T1')).toHaveAttribute('data-state', 'Free')
  await goOnDuty(waiter, tenant)
  const guest = await guestPage(browser, tenant, 'T1')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  await expect(tile('T1')).toHaveAttribute('data-state', 'Calling', { timeout: 5_000 })
  await expect(manager.getByTestId('count-unassigned')).toHaveText('1')
  const row = manager.getByTestId('attention-task')
  await expect(row).toContainText('Unassigned')
  await row.getByTestId('assign-task').click()
  await manager.getByTestId('assign-dialog').getByRole('button', { name: /Ravi Kumar/ }).click()
  await expect(manager.getByTestId('attention-task')).toHaveCount(0)
  await expect(manager.getByTestId('count-unassigned')).toHaveText('0')
  await openView(waiter, 'Waiter')
  await expect(waiter.getByTestId('now-list').getByTestId('task-claim')).toBeVisible()   // it arrived on Ravi's phone
})

test('the manager sees who is on duty and can switch them off', async () => {
  await expect(manager.getByTestId('duty-list')).toContainText('Ravi Kumar')
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('duty-list').getByRole('button', { name: 'Switch off' }).click()
  await expect(manager.getByTestId('duty-list')).toContainText('Nobody is on duty')
  await expect(manager.getByTestId('attention-task')).toContainText('Unassigned')   // Ravi's unanswered call is back in the pool
  await expect(waiter.getByTestId('off-duty')).toBeVisible({ timeout: 5_000 })
})

test('a party is seated, moved to a free table and the table released, all from the table sheet', async () => {
  await tile('T2').click()
  const sheet = manager.getByTestId('table-sheet')
  await sheet.getByTestId('open-table').click()
  await expect(sheet.getByTestId('table-state')).toContainText('Seated')
  await sheet.getByTestId('move-target').selectOption({ label: 'T6 (4 seats)' })
  await sheet.getByTestId('move-table').click()
  await expect(manager.getByTestId('table-sheet')).toHaveCount(0)
  await expect(tile('T6')).toHaveAttribute('data-state', 'Seated')
  const filters = manager.getByRole('group', { name: 'Filter tables' })
  await filters.getByRole('button', { name: 'Free' }).click()
  await expect(tile('T6')).toHaveCount(0)
  await filters.getByRole('button', { name: 'In use' }).click()
  await expect(tile('T6')).toBeVisible()
  await filters.getByRole('button', { name: 'All' }).click()
  await expect(tile('T2')).toHaveAttribute('data-state', 'Free')
  const search = manager.getByRole('searchbox', { name: 'Find a table' })
  await search.fill(' t6 ')
  await expect(tile('T2')).toHaveCount(0)
  const compact = manager.getByRole('button', { name: 'Compact view' })
  await compact.click()
  await expect(manager.getByTestId('floor-grid')).toHaveAttribute('data-compact', 'true')
  await expect(tile('T6')).toBeVisible()
  await compact.click()
  await search.clear()
  await tile('T6').click()
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('release-table').click()
  await expect(tile('T6')).toHaveAttribute('data-state', 'Free')
})

test('pausing guest ordering asks first, and the gate is chosen in Settings', async () => {
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('ordering-switch').click()
  await expect(manager.getByTestId('ordering-switch')).toHaveAttribute('aria-checked', 'false')
  expect((await config()).ordering_enabled).toBe(false)
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('ordering-switch').click()
  await expect(manager.getByTestId('ordering-switch')).toHaveAttribute('aria-checked', 'true')

  await openView(manager, 'Settings')
  await manager.getByTestId('gate-setting').getByText('Confirm the first order').click()
  await manager.getByTestId('gate-setting').getByRole('button', { name: 'Save' }).click()
  await expect.poll(async () => (await config()).visit_gate).toBe('ACCEPT_FIRST_ORDER')
  await manager.getByTestId('gate-setting').getByText('No check').click()
  await manager.getByTestId('gate-setting').getByRole('button', { name: 'Save' }).click()
  await expect.poll(async () => (await config()).visit_gate).toBe('NONE')
})

test('under "confirm the first order" a held order waits on the floor; Accept sends it to the kitchen at once and the guest sees it move', async ({ browser }) => {
  await setGate(manager, tenant, 'ACCEPT_FIRST_ORDER')
  await openView(manager, 'Floor')
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await expect(kitchen.getByTestId('stream-status')).toHaveText('Live')
  const guest = await guestPage(browser, tenant, 'T3')
  const order = await orderOnScreen(guest, 'Veg Biryani')
  expect(order.held).toBe(true)
  await expect(guest.getByTestId('pending-banner')).toContainText('Waiting for the team to confirm your table')
  const status = guest.getByTestId('order-card').locator('.order-status')
  await expect(status).toHaveText('Waiting')

  // Held: the floor asks for a decision, and the kitchen has not been shown anything.
  await expect(manager.getByTestId('count-pending')).toHaveText('1', { timeout: 5_000 })
  await expect(tile('T3')).toHaveAttribute('data-state', 'Waiting for confirmation')
  const row = manager.getByTestId('attention-list').locator('.attention-row', { hasText: 'Waiting for confirmation' })
  await expect(row).toContainText('T3')
  await expect(kitchen.getByTestId('kitchen-view')).toHaveAttribute('aria-busy', 'false')   // a loaded display, showing no ticket
  await expect(kitchen.getByTestId('ticket')).toHaveCount(0)
  await row.getByRole('button', { name: 'Review' }).click()
  const sheet = manager.getByTestId('table-sheet')
  await expect(sheet.getByTestId('pending-visit')).toContainText('1 × Veg Biryani')

  await sheet.getByTestId('pending-accept').click()
  const pushed = await timed('manager taps Accept -> ticket on the kitchen display', () => expect(kitchen.getByTestId('ticket')).toHaveCount(1, { timeout: 5_000 }))
  expect(pushed, 'pushed, not polled: the display polls every 10 seconds').toBeLessThan(3_000)
  await expect(kitchen.getByTestId('ticket')).toContainText('Veg Biryani')
  await timed('manager taps Accept -> the guest\'s order reads Received', () => expect(status).toHaveText('Received', { timeout: 5_000 }))
  await expect(guest.getByTestId('pending-banner')).toHaveCount(0)
  await expect(manager.getByTestId('count-pending')).toHaveText('0')
  await kitchen.getByTestId('ticket-all').click()
  await expect(status).toHaveText('Being prepared', { timeout: 5_000 })
  await manager.getByRole('button', { name: 'Close dialog' }).click()
  await setGate(manager, tenant, 'NONE')
})

test('the floor fits a phone: two columns of tiles, thumb-sized controls, no sideways scroll', async () => {
  await manager.setViewportSize(PHONE)
  await openView(manager, 'Floor')
  await expectTapTarget(tile('T1'))
  await expectTapTarget(manager.getByTestId('ordering-switch'))
  await expectTapTarget(manager.getByTestId('assign-task').first())
  await expectTapTargets(manager, '[data-testid="floor-view"] button')
  await tile('T1').click()
  await expect(manager.getByTestId('table-sheet')).toBeVisible()
  await expectTapTargets(manager.locator('.staff-modal'), 'button, select')
  await expectNoSidewaysScroll(manager)
  await manager.getByRole('button', { name: 'Close dialog' }).click()
  const columns = await manager.getByTestId('floor-grid').evaluate(grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length)
  expect(columns).toBe(2)
  await expectNoSidewaysScroll(manager)
})
