import { expect, test } from '@playwright/test'
import { PHONE, call, closeAll, expectNoProblems, expectNoSidewaysScroll, allowOn, blankPage, openView, seedTenant, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const navLabels = (page: import('@playwright/test').Page) => page.locator('.staff-sidebar nav button span').allTextContents()

test('a kitchen account lands on the kitchen display and cannot reach the floor or waiter views or their routes', async ({ browser }) => {
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await expect(kitchen).toHaveURL(/\/staff\/kitchen$/)
  await expect(kitchen.getByTestId('kitchen-view')).toBeVisible()
  expect(await navLabels(kitchen)).toEqual(['Kitchen', 'Account'])
  for (const view of ['floor', 'waiter', 'tables', 'settings']) {
    await kitchen.goto(`/staff/${view}`)
    await expect(kitchen).toHaveURL(/\/staff\/kitchen$/)
    await expect(kitchen.getByTestId('kitchen-view')).toBeVisible()
  }
  expect((await call(kitchen, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T1').id}/open`)).status()).toBe(403)
  expect((await call(kitchen, 'PUT', `/api/v1/staff/outlets/${tenant.outlet_id}/duty`, { on_duty: true })).status()).toBe(403)
})

test('a waiter lands on the waiter view and a cashier on the billing tables', async ({ browser }) => {
  const waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await expect(waiter).toHaveURL(/\/staff\/waiter$/)
  await expect(waiter.getByTestId('waiter-view')).toBeVisible()
  await expect(waiter.getByTestId('bottom-bar').locator('button')).toHaveText(['Waiter', 'Account'])
  const cashier = await staffPage(browser, tenant, 'cashier')
  await expect(cashier).toHaveURL(/\/staff\/tables$/)
  expect(await navLabels(cashier)).toEqual(['Tables', 'Account'])
  await expect(cashier.locator('.table-grid')).toBeVisible()
})

test('a manager lands on the floor, switches between every view, and the choice survives a reload', async ({ browser }) => {
  const manager = await staffPage(browser, tenant, 'manager')
  await expect(manager).toHaveURL(/\/staff\/floor$/)
  const features = await (await manager.request.get('/api/v1/staff/me')).json()
  const more = ['Menu', ...(features.reports_enabled ? ['Reports'] : []), 'Settings', 'Team']
  expect(await navLabels(manager)).toEqual(['Floor', 'Kitchen', 'Waiter', 'Tables', ...more])
  await openView(manager, 'Kitchen')
  await expect(manager).toHaveURL(/\/staff\/kitchen$/)
  await manager.goBack()
  await expect(manager.getByTestId('floor-view')).toBeVisible()
  await openView(manager, 'Waiter')
  await manager.goto('/staff')                     // no view in the address: the last one used here
  await expect(manager).toHaveURL(/\/staff\/waiter$/)

  await manager.setViewportSize(PHONE)             // five buttons at most: four views and More
  await expect(manager.getByTestId('bottom-bar').locator('button')).toHaveText(['Floor', 'Kitchen', 'Waiter', 'Tables', 'More'])
  await manager.getByTestId('bar-more').click()
  await expect(manager.getByTestId('more-menu').locator('button')).toHaveText(more)
  await manager.getByTestId('more-menu').getByText('Team').click()
  await expect(manager).toHaveURL(/\/staff\/account$/)
  const bar = await manager.getByTestId('bar-more').boundingBox()
  expect(Math.min(bar!.width, bar!.height)).toBeGreaterThanOrEqual(44)
})

test('someone removed from the team can sign in but sees only that they have no access, and can sign out', async ({ browser }) => {
  const page = await blankPage(browser, PHONE)
  allowOn(page, /^401 GET \/api\/v1\/staff\/(me|outlets)$/)   // nobody is signed in yet: the portal asks, is refused, and shows the form
  await page.goto('/staff')
  await page.fill('.staff-login-form input[type=email]', tenant.staff.former.email)
  await page.fill('.staff-login-form input[type=password]', tenant.password)
  await page.click('.staff-login-form button.staff-primary')
  await expect(page.getByTestId('no-access')).toContainText('No restaurant access')
  await expect(page.getByTestId('no-access')).toContainText(tenant.staff.former.email)
  await expect(page.locator('.staff-sidebar, .staff-mobile-nav, .staff-topbar')).toHaveCount(0)
  await expect(page.locator('button, a[href], input, select')).toHaveCount(1)   // signing out is all there is to do
  const signOut = await page.getByTestId('no-access-sign-out').boundingBox()
  expect(signOut!.height).toBeGreaterThanOrEqual(44)
  await page.getByTestId('no-access-sign-out').click()
  await expect(page.locator('.staff-login-form')).toBeVisible()
})

test('the narrow staff workspace resets scroll and returns keyboard focus when an overlay closes', async ({ browser }) => {
  const manager = await staffPage(browser, tenant, 'manager', { width: 320, height: 650 })
  await openView(manager, 'Settings')
  await expectNoSidewaysScroll(manager)
  await manager.getByRole('link', { name: 'Tax and billing' }).click()
  await expect.poll(() => manager.evaluate(() => window.scrollY)).toBeGreaterThan(200)

  const more = manager.getByTestId('bar-more')
  await more.click()
  await expect(manager.getByTestId('more-menu')).toBeVisible()
  await manager.keyboard.press('Escape')
  await expect(manager.getByTestId('more-menu')).toBeHidden()
  await expect(more).toBeFocused()

  await manager.getByTestId('bar-tables').click()
  await expect(manager.getByRole('heading', { name: 'Tables', level: 1 })).toBeFocused()
  await expect.poll(() => manager.evaluate(() => window.scrollY)).toBe(0)
  const add = manager.getByRole('button', { name: 'Add table' })
  await add.click()
  const dialog = manager.getByRole('dialog', { name: 'Add dining table' })
  await expect(dialog.getByRole('textbox', { name: 'Table name' })).toBeFocused()
  await manager.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(add).toBeFocused()
})
