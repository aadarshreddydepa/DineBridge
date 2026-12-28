import { expect, test, type Page } from '@playwright/test'
import { SELLER, allowOn, billByApi, closeAll, enableBilling, expectNoProblems, expectTapTarget, guestPage, orderByApi, payByApi, seedTenant, serveEverything, staffPage, type Tenant } from '../support/world'

// What a guest sees of the bill: the tax note and the seller on the menu, the estimate while the
// visit runs, the issued bill with its PDF, and the paid bill after the table has closed. Never
// another table's. The tests run in order: the second issues the bill the third pays.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let manager: Page
let guest: Page
let bill: { id: string; invoice_number: string; due_paise: number }
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  await enableBilling(await staffPage(browser, tenant, 'owner'), tenant)
  manager = await staffPage(browser, tenant, 'manager')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const ourTable = (page: Page) => page.locator('.mobile-nav button', { hasText: 'Our table' }).click()

test('the basket shows tax on top of the menu price', async ({ browser }) => {
  const page = await guestPage(browser, tenant, 'T1')
  await expect(page.getByTestId('legal-footer')).toContainText('E2E Foods Private Limited')
  await expect(page.getByTestId('legal-footer')).toContainText(`GSTIN ${SELLER.gstin}`)
  await expect(page.getByTestId('legal-footer')).toContainText(`FSSAI Lic. No. ${SELLER.fssai}`)
  await page.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-name').click()
  await page.getByRole('button', { name: 'Increase quantity' }).click()
  await page.locator('.item-sheet .sheet-action .primary-button').click()
  await page.locator('.header-cart').click()
  const total = page.locator('.basket-total')
  await expect(total).toContainText('CGST (2.5%)₹8')
  await expect(total).toContainText('SGST (2.5%)₹8')
  await expect(page.locator('.checkout-button')).toHaveText('Place order · ₹336')
  await page.locator('.cart-line .quantity button').last().click()
  await expect(page.locator('.checkout-button')).toHaveText('Place order · ₹672')
})

test('a guest sees the estimate, then the issued bill and its PDF; another table sees neither', async ({ browser }) => {
  guest = await guestPage(browser, tenant, 'T2')
  const other = await guestPage(browser, tenant, 'T3')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka', quantity: 1 })   // 320.00 + 8.00 + 8.00
  await guest.getByTestId('bill-tab').click({ timeout: 20_000 })
  await expect(guest.getByTestId('view-bill')).toContainText('₹336.00', { timeout: 20_000 })   // a table without a visit is polled every 15 s
  await expectTapTarget(guest.getByTestId('view-bill'))
  await expect(guest.getByTestId('table-subtotal')).toHaveCount(0)      // replaced by the estimate
  await guest.getByTestId('view-bill').click()
  await expect(guest.getByTestId('bill-title')).toHaveText('Estimate')
  await expect(guest.getByTestId('estimate-note')).toHaveText('Final bill is issued by the restaurant.')

  await serveEverything(manager, order)
  bill = await billByApi(manager, order.visit_id)
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)   // pushed by the stream
  await expect(guest.getByTestId('bill-title')).toHaveText('Tax Invoice')
  await expect(guest.getByTestId('bill-due')).toHaveText('₹336.00')
  // The slip on the phone says what the 80 mm roll prints, and the download is that roll.
  const slip = guest.getByTestId('bill-view')
  for (const part of ['1 × 320.00, SAC 996331', 'Taxable value320.00', 'CGST @ 2.5%8.00', 'Rupees Three Hundred Thirty-Six Only', `GSTIN: ${SELLER.gstin}`]) await expect(slip).toContainText(part)
  await expect(guest.getByTestId('guest-download-bill')).toHaveAttribute('href', /\?template=THERMAL_80&/)
  await expectTapTarget(guest.getByTestId('guest-download-bill'))
  const href = await guest.getByTestId('guest-download-bill').getAttribute('href')
  const pdf = await guest.request.get(href!)
  expect(pdf.status()).toBe(200)
  expect(pdf.headers()['content-type']).toContain('application/pdf')
  expect((await pdf.body()).subarray(0, 5).toString()).toBe('%PDF-')

  await ourTable(other)
  await expect(other.getByTestId('table-orders')).toBeVisible()
  await expect(other.getByTestId('guest-bill')).toHaveCount(0)
  expect(await (await other.request.get('/api/v1/bill')).json()).toMatchObject({ estimate: null, bill: null })
  expect((await other.request.get('/api/v1/bill/pdf')).status()).toBe(404)
})

test('the paid bill stays on the phone after the table has closed, also after a reload', async () => {
  // The payment ends the visit and with it this phone's access: that is how it finds out, and
  // after the reload the page asks once more who it is.
  allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream|access)$/)
  await payByApi(manager, bill)
  await expect(guest.getByTestId('access-ended')).toContainText('Your bill is under', { timeout: 20_000 })
  await expect(guest.getByTestId('bill-status')).toHaveText(/^PAID \d/)
  await expect(guest.getByTestId('bill-tenders')).toHaveText('Cash336.00')
  await guest.reload()
  await guest.waitForSelector('.dish-card')
  await guest.getByTestId('bill-tab').click({ timeout: 20_000 })
  await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)
  await expect(guest.getByTestId('bill-status')).toHaveText(/^PAID \d/)
})
