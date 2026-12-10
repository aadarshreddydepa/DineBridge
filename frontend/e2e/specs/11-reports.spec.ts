import { expect, test } from '@playwright/test'
import { PHONE, billByApi, closeAll, enableBilling, expectNoProblems, guestPage, openView, orderByApi, payByApi, seedTenant, serveEverything, staffPage } from '../support/world'

test.skip(process.env.E2E_REPORTS !== '1', 'Requires an API started with REPORTS_ENABLED=1.')
test.afterEach(() => expectNoProblems())
test.afterAll(closeAll)

test('a manager sees sales and payments from a posted bill and can export them', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager', PHONE)
  await enableBilling(await staffPage(browser, tenant, 'owner'), tenant)
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka', quantity: 1 })
  await serveEverything(manager, order)
  const bill = await billByApi(manager, order.visit_id)
  await guest.close()
  await payByApi(manager, bill)

  await openView(manager, 'Reports')
  await expect(manager.getByRole('region', { name: 'Sales breakdown' })).toContainText('₹336.00')
  await manager.getByRole('button', { name: 'Payments', exact: true }).click()
  await expect(manager.getByRole('region', { name: 'Payments breakdown' })).toContainText('₹336.00')
  const downloadable = manager.waitForEvent('download')
  await manager.getByRole('link', { name: 'Download CSV' }).click()
  expect((await downloadable).suggestedFilename()).toMatch(/^payments_.*\.csv$/)

  await manager.getByRole('button', { name: 'Tax', exact: true }).click()
  const taxes = manager.getByRole('region', { name: 'Tax breakdown' })
  await expect(taxes).toContainText('₹320.00')
  await expect(taxes).toContainText('5%')
  await expect(manager.getByRole('region', { name: 'Document numbers' })).toContainText(bill.invoice_number)
  const taxDownload = manager.waitForEvent('download')
  await manager.getByRole('link', { name: 'Download CSV' }).click()
  expect((await taxDownload).suggestedFilename()).toMatch(/^tax_.*\.csv$/)
})
