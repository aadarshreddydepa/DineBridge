import { expect, test } from '@playwright/test'
import { PHONE, call, closeAll, expectNoProblems, goOnDuty, guestPage, openView, seedTenant, staffPage, type Tenant } from '../support/world'

// @slow: waits out the real timers (60 s amber, 120 s red and take-over). Run with `npm run test:slow`.
let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

test('an unanswered call turns amber, then red; only then may another waiter take it, and the manager is told @slow', async ({ browser }) => {
  test.setTimeout(200_000)
  const ravi = await staffPage(browser, tenant, 'waiter', PHONE)
  const asha = await staffPage(browser, tenant, 'waiter2', PHONE)
  const manager = await staffPage(browser, tenant, 'manager')
  await goOnDuty(ravi, tenant, ['T1'])
  await goOnDuty(asha, tenant)
  await openView(ravi, 'Waiter')
  await openView(asha, 'Waiter')
  await openView(manager, 'Floor')
  const guest = await guestPage(browser, tenant, 'T1')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })

  const card = ravi.getByTestId('now-list').getByTestId('task-call')
  await expect(card).toHaveClass(/calm/, { timeout: 5_000 })
  // Asha's list is loaded (it is drawn only once her duty is known) and the manager's floor shows
  // the call: only then does "none" mean that the call is not offered and not yet escalated.
  await expect(asha.getByTestId('grab-list')).toContainText('Nothing unassigned.')
  await expect(asha.getByTestId('grab-list').getByTestId('task-call')).toHaveCount(0)   // it is Ravi's: not up for grabs
  await expect(manager.getByTestId('floor-tile').filter({ hasText: 'T1' })).toHaveAttribute('data-state', 'Calling', { timeout: 5_000 })
  await expect(manager.getByTestId('attention-task')).toHaveCount(0)
  await expect(card).toHaveClass(/warn/, { timeout: 70_000 })
  await expect(card).toHaveClass(/late/, { timeout: 70_000 })
  await expect(manager.getByTestId('attention-task')).toContainText('Ravi has not answered')
  const take = asha.getByTestId('grab-list').getByTestId('task-take')
  await expect(take).toBeEnabled()
  await take.click()
  await expect(asha.getByTestId('now-list').getByTestId('task-done')).toBeVisible()
  await expect(ravi.getByTestId('now-list').getByTestId('task-call')).toHaveCount(0)
})
