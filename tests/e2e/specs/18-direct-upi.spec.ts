import { expect, test, type Page } from '@playwright/test'
import { PHONE, allowOn, billByApi, closeAll, enableBilling, expectNoProblems, expectNoSidewaysScroll, expectTapTarget, guestPage,
  openView, orderByApi, seedTenant, serveEverything, staffPage, type Tenant } from '../support/world'

// UPI straight into the restaurant's account: the owner sets the ID, the guest pays in their own
// app and says so, and the bill is paid only once someone at the till has seen the money.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let owner: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  owner = await staffPage(browser, tenant, 'owner')
  await enableBilling(owner, tenant)
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

test('the owner checks the UPI ID by scanning it before saving', async () => {
  await openView(owner, 'Settings')
  await owner.locator('.staff-settings-links').getByText('Tax and billing').click()
  const field = owner.getByTestId('upi-id')
  await field.fill('kitchen')
  await expect(owner.getByTestId('upi-check')).toHaveCount(0)
  await expect(owner.getByTestId('save-billing-settings')).toBeDisabled()
  await field.fill('e2e.kitchen@okhdfcbank')
  await expect(owner.getByTestId('upi-check').locator('svg')).toBeVisible()
  await owner.getByTestId('save-billing-settings').click()
  await expect(owner.getByText('Tax and billing settings saved.')).toBeVisible()
  await owner.reload()
  await expect(owner.getByTestId('upi-id')).toHaveValue('e2e.kitchen@okhdfcbank')
})

test('a guest pays by UPI and the bill closes when the cashier has seen the money', async ({ browser }) => {
  const cashier = await staffPage(browser, tenant, 'cashier', PHONE)
  const waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka', quantity: 1 })   // 336.00 with tax
  await serveEverything(owner, order)
  const bill = await billByApi(owner, order.visit_id)
  await guest.getByTestId('bill-tab').click({ timeout: 20_000 })
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number, { timeout: 20_000 })

  const pay = guest.getByTestId('upi-pay')
  const link = new URL((await pay.getAttribute('href'))!)
  expect(link.protocol).toBe('upi:')
  expect(Object.fromEntries(link.searchParams)).toMatchObject({ pa: 'e2e.kitchen@okhdfcbank', am: '336.00', cu: 'INR', tn: `Bill ${bill.invoice_number.replaceAll('/', '-')}` })
  await expectTapTarget(pay)
  await guest.getByText('Pay from another phone').click()
  await expect(guest.getByTestId('upi-qr')).toBeVisible()
  await expectNoSidewaysScroll(guest)

  await guest.getByTestId('upi-paid').click()
  await expect(guest.getByTestId('guest-upi')).toContainText('Checking your payment')
  const claim = cashier.getByTestId('upi-claim')
  await expect(claim).toContainText('T1 says they paid ₹336.00 by UPI')
  await expectTapTarget(claim.getByTestId('upi-received'))
  await expectNoSidewaysScroll(cashier)
  await expect(waiter.getByTestId('upi-claim')).toHaveCount(0)

  // Nothing in the bank app: the guest is told, and may say it again.
  await claim.getByTestId('upi-not-received').click()
  await expect(claim).toHaveCount(0)
  await expect(guest.getByTestId('upi-not-found')).toBeVisible()
  await guest.getByTestId('upi-paid').click()
  await expect(claim).toBeVisible()
  await claim.getByTestId('upi-received').click()
  await expect(cashier.locator('dialog.action-dialog')).toContainText('₹336.00')
  allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream|access)$/)
  await cashier.locator('dialog.action-dialog button[type=submit]').click()
  await expect(claim).toHaveCount(0)
  await expect(guest.getByTestId('bill-status')).toHaveText(/^PAID \d/, { timeout: 20_000 })
  await expect(guest.getByTestId('bill-tenders')).toHaveText('UPI336.00')
  await expect(guest.getByTestId('guest-upi')).toHaveCount(0)
})
