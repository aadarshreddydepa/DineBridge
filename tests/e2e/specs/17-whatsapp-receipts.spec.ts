import { readFileSync } from 'node:fs'
import { randomInt } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { allowOn, billByApi, call, closeAll, enableBilling, expectNoProblems, expectTapTarget, guestPage,
  openView, orderByApi, payByApi, seedTenant, serveEverything, staffPage } from '../support/world'

test.skip(process.env.E2E_GUEST_WHATSAPP_RECEIPTS !== '1', 'Requires the local simulated Meta transport.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('a WhatsApp copy requires consent and each bill and recipient send only once', async ({ browser }) => {
  const logFile = process.env.E2E_WHATSAPP_SEND_LOG
  if (!logFile) throw new Error('Set E2E_WHATSAPP_SEND_LOG to the test API’s send log path.')
  const records = () => readFileSync(logFile, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line))
  expect(records()).toContainEqual({ fixture: 'dinebridge-whatsapp-local' })
  const messages = () => records().filter(row => row.message_id)
  const before = messages().length
  const phone = `70${randomInt(10000000, 99999998)}`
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
  await expect(guest.getByRole('region', { name: 'Send a WhatsApp copy' })).toHaveCount(0)

  allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream|access)$/)
  await payByApi(manager, bill)
  await expect(guest.getByTestId('bill-status')).toHaveText('Paid')
  const guestForm = guest.getByRole('region', { name: 'Send a WhatsApp copy' })
  const send = guestForm.getByRole('button', { name: 'Send my bill on WhatsApp' })
  await guestForm.getByLabel('WhatsApp number').fill('1234567890')
  await guestForm.getByRole('checkbox', { name: /may use this number/ }).check()
  await expect(send).toBeDisabled()
  await guestForm.getByLabel('WhatsApp number').fill(`+91 ${phone.slice(0, 5)}-${phone.slice(5)}`)
  await expectTapTarget(send)
  await send.click()
  await expect(guestForm.getByRole('status')).toContainText('Request received')
  expect(messages().slice(before)).toEqual([
    expect.objectContaining({ template: 'bill_receipt_v1', invoice: bill.invoice_number }),
  ])

  // Counter staff need separate confirmation, and repeating the same recipient is idempotent.
  await openView(manager, 'Tables')
  await manager.getByTestId('bill-row').filter({ hasText: bill.invoice_number }).click()
  const staffForm = manager.getByRole('region', { name: 'Send a WhatsApp copy' })
  await staffForm.getByLabel('WhatsApp number').fill(phone)
  const staffSend = staffForm.getByRole('button', { name: 'Send bill on WhatsApp' })
  await expect(staffSend).toBeDisabled()
  await staffForm.getByRole('checkbox', { name: /The guest asked DineBridge/ }).check()
  await staffSend.click()
  await expect(staffForm.getByRole('status')).toContainText('Request received')
  expect(messages()).toHaveLength(before + 1)

  const another = await call(manager, 'POST', `/api/v1/staff/bills/${bill.id}/receipt/whatsapp`,
    { phone: String(Number(phone) + 1), consent: true, consent_version: 'v1' })
  expect(another.status()).toBe(202)
  expect(messages()).toHaveLength(before + 2)
  await expect(guest.getByTestId('guest-download-bill')).toBeVisible()
})
