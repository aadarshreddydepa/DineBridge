import { expect, test } from '@playwright/test'
import { tableOf, beeps, tickets, closeAll, expectNoProblems, guestPage, allowOn, blankPage, openView, seedTenant, staffPage, type Tenant } from '../support/world'

// What already worked before the service flow: sign-in through the form, a guest's order through
// the real menu, and the kitchen hearing about it at once. Later tasks must keep this green.
let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

test('a staff member signs in through the form and signs out again', async ({ browser }) => {
  const page = await blankPage(browser)
  allowOn(page, /^401 GET \/api\/v1\/staff\/(me|outlets)$/)   // nobody is signed in yet: the portal asks, is refused, and shows the form
  await page.goto('/staff')
  await page.getByRole('button', { name: 'Use light mode' }).click()
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
  await page.getByRole('button', { name: 'Use dark mode' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.getByRole('button', { name: 'Show password' }).click()
  await expect(page.getByLabel('Password', { exact: true })).toHaveAttribute('type', 'text')
  await page.getByRole('button', { name: 'Hide password' }).click()
  await page.fill('.staff-login-form input[type=email]', tenant.staff.owner.email)
  await page.fill('.staff-login-form input[type=password]', tenant.password)
  await page.click('.staff-login-form button.staff-primary')
  await expect(page.locator('.staff-app')).toBeVisible()
  await expect(page.locator('.staff-outlet-identity')).toContainText('E2E Kitchen')
  await page.locator('.staff-sidebar-bottom button[aria-label="Sign out"]').click()
  await expect(page.locator('.staff-login-form')).toBeVisible()
})

test('a guest orders from the menu and the kitchen sees and hears it within seconds', async ({ browser }) => {
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
  await kitchen.locator('.staff-topbar h1').click()  // any tap: browsers allow sound only after one
  await expect(kitchen.getByTestId('kitchen-view')).toHaveAttribute('aria-busy', 'false')   // loaded: only now does "no tickets" mean none
  await expect(tickets(kitchen)).toHaveCount(0)

  const guest = await guestPage(browser, tenant, 'T1')
  await expect(guest.locator('.table-pill')).toContainText('T1')
  await guest.setViewportSize({ width: 320, height: 740 })
  await guest.getByRole('button', { name: 'Explore the menu' }).click()
  const preference = guest.getByRole('group', { name: 'Menu preference' })
  await preference.getByRole('button', { name: 'Non-veg' }).click()
  await expect(preference.getByRole('button', { name: 'Non-veg' })).toHaveAttribute('aria-pressed', 'true')
  await preference.getByRole('button', { name: 'Veg', exact: true }).click()
  await guest.getByLabel('Search the menu').fill('Paneer')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  const placed = guest.waitForResponse(response => new URL(response.url()).pathname.endsWith('/api/v1/orders') && response.request().method() === 'POST')
  await guest.locator('.cart-sheet .checkout-button').click()
  expect((await placed).status()).toBe(201)
  await expect(guest.locator('.order-card')).toHaveCount(1)
  await expect(guest.locator('.order-card')).toContainText('Paneer Tikka')

  await expect(tickets(kitchen)).toHaveCount(1, { timeout: 5_000 })  // pushed, not polled: polling is every 10 s
  await expect(tickets(kitchen)).toContainText('Paneer Tikka')
  await expect.poll(() => beeps(kitchen)).toBeGreaterThanOrEqual(2)  // one alert is two tones
})

test('a later QR scan cannot redirect an open basket to a different table', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T3')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  allowOn(guest, /^409 (POST|GET) \/api\/v1\/(orders|table|events\/stream)$/)
  const scan = await guest.request.get(tableOf(tenant, 'T4').qr_path, { maxRedirects: 0 })
  const next = new URL(scan.headers().location)
  await guest.locator('.cart-sheet .checkout-button').click()
  await expect(guest.locator('.cart-sheet')).toContainText('Another table was scanned')
  await guest.goto(next.pathname + next.search)
  await expect(guest.locator('.table-pill')).toContainText('T4')
  await expect(guest.locator('.cart-badge')).toHaveCount(0)
  expect((await (await guest.request.get('/api/v1/table')).json()).orders).toHaveLength(0)
})

test('a submitted basket cannot change while waiting for the server', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T5')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await guest.route('**/api/v1/orders?*', async route => { await gate; await route.continue() })
  const sheet = guest.locator('.cart-sheet')
  await sheet.locator('.checkout-button').click()
  try {
    await expect(sheet.getByRole('button', { name: 'Add one Paneer Tikka' })).toBeDisabled()
    await expect(sheet.getByRole('button', { name: 'Remove one Paneer Tikka' })).toBeDisabled()
  } finally { release() }
  await expect(guest.locator('.order-card')).toHaveCount(1)
})
