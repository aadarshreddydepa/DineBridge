import { expect, test, type Page } from '@playwright/test'
import { PHONE, call, expectNoSidewaysScroll, expectTapTarget, goOnDuty, guestPage, openView, problems, seedTenant, staffPage, type Tenant } from '../support/world'

let tenant: Tenant
let manager: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  manager = await staffPage(browser, tenant, 'manager')
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await openView(manager, 'Floor')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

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
  await expect(tile('T2')).toHaveAttribute('data-state', 'Free')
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

test('the floor fits a phone: two columns of tiles, thumb-sized controls, no sideways scroll', async () => {
  await manager.setViewportSize(PHONE)
  await openView(manager, 'Floor')
  await expectTapTarget(tile('T1'))
  await expectTapTarget(manager.getByTestId('ordering-switch'))
  await expectTapTarget(manager.getByTestId('assign-task').first())
  const columns = await manager.getByTestId('floor-grid').evaluate(grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length)
  expect(columns).toBe(2)
  await expectNoSidewaysScroll(manager)
})
