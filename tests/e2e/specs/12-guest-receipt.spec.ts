import { expect, test } from '@playwright/test'
import { allowOn, billByApi, closeAll, enableBilling, expectNoProblems, expectTapTarget,
  guestPage, orderByApi, payByApi, seedTenant, serveEverything, staffPage } from '../support/world'

test.skip(process.env.E2E_GUEST_EMAIL_RECEIPTS !== '1', 'Requires GUEST_EMAIL_RECEIPTS=1 and a local mail catcher.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('a guest can email the paid bill after giving consent', async ({ browser }) => {
  const tenant = seedTenant()
  await enableBilling(await staffPage(browser, tenant, 'owner'), tenant)
  const manager = await staffPage(browser, tenant, 'manager')
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka' })
  await serveEverything(manager, order)
  const bill = await billByApi(manager, order.visit_id)
  await guest.reload()
  await guest.locator('.mobile-nav button', { hasText: 'Our table' }).click()
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)
  await expect(guest.getByRole('heading', { name: 'Email a copy' })).toHaveCount(0)

  allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream|access)$/)
  await payByApi(manager, bill)
  await expect(guest.getByTestId('bill-status')).toHaveText('Paid')
  const button = guest.getByRole('button', { name: 'Email my bill' })
  await expect(button).toBeDisabled()
  await guest.getByLabel('Email address').fill('receipt-browser@example.invalid')
  await expect(button).toBeDisabled()
  await guest.getByRole('checkbox', { name: /may use this address/ }).check()
  await expectTapTarget(button)
  const accepted = guest.waitForResponse(response => new URL(response.url()).pathname.endsWith('/api/v1/bill/receipt'))
  await button.click()
  expect((await accepted).status()).toBe(202)
  await expect(guest.getByRole('status').filter({ hasText: 'Request received' })).toBeVisible()
  await expect(guest.getByTestId('guest-download-bill')).toBeVisible()
})
