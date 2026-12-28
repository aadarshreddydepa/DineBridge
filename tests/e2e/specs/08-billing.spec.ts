import { expect, test, type Browser, type Locator, type Page } from '@playwright/test'
import { pick, PHONE, SELLER, billByApi, call, closeAll, expectNoProblems, expectNoSidewaysScroll, expectTapTarget, guestPage, leave, openView, orderByApi, seedTenant, serveEverything, staffPage, type Tenant } from '../support/world'

// DineBridge as the outlet's billing system, through the screens: the owner switches it on, a
// cashier bills and is paid, a manager cancels a bill, and the estimate follows discounts.
// The tests run in order and share one restaurant: its bill numbers are part of what is checked.
// After a failure the rest are skipped, not run against bills that are not there.
test.describe.configure({ mode: 'serial' })
let tenant: Tenant
let owner: Page
let manager: Page
let cashier: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant({ withoutBilling: true })
  owner = await staffPage(browser, tenant, 'owner')
  manager = await staffPage(browser, tenant, 'manager')
  cashier = await staffPage(browser, tenant, 'cashier')
})
test.afterEach(() => { expectNoProblems() })
test.afterAll(async () => { await closeAll() })

const config = async () => (await owner.request.get(`/api/v1/outlets/${tenant.outlet_id}/config`)).json()
const LOGO = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64')
const loaded = (picture: Locator) => picture.evaluate(element => (element as HTMLImageElement).naturalWidth > 0)
// The Tables screen's panel for one table, on `page`.
async function openTable(page: Page, label: string) {
  await openView(page, 'Tables')
  await page.locator('.table-card', { hasText: label }).locator('.table-card-main').click()
  return page.getByTestId('visit-bill')
}
// A served order at a table, ready to be billed. The guest's phone is put away once it has
// ordered: it is not what these tests are about, and a paid bill ends its access.
async function servedTable(browser: Browser, label: string, dish: string, quantity: number) {
  const guest = await guestPage(browser, tenant, label)
  const order = await orderByApi(guest, tenant, { dish, quantity })
  await leave(guest)
  await serveEverything(manager, order)
  return order as { id: string; visit_id: string }
}
// "Issue bill" asks once more, with the total, before the bill takes its number.
async function issueOnScreen(page: Page, panel: ReturnType<Page['getByTestId']>, total: string) {
  await panel.getByTestId('issue-bill').click()
  await expect(page.getByRole('alertdialog')).toContainText(`Issue the bill for ${total}`)
  await page.getByRole('alertdialog').getByRole('button', { name: 'Issue bill', exact: true }).click()
}

test('the owner completes the legal profile, chooses the tax rate and switches billing on', async () => {
  await openView(owner, 'Settings')
  await owner.locator('.staff-settings-links').getByText('Tax and billing').click()
  const toggle = owner.getByTestId('billing-mode-switch')
  await expect(toggle).toBeDisabled()                                   // nothing is billed before the seller is known
  await expect(owner.getByTestId('billing-missing')).toContainText('legal profile')

  await owner.locator('.staff-settings-links').getByText('Legal profile').click()
  const profile = owner.getByTestId('legal-profile')
  await expect(profile.getByLabel(/^PAN/)).toHaveCount(0)
  await profile.getByTestId('profile-gstin').fill('29ABCDE1234F1ZX')    // one character off
  await expect(profile.getByTestId('gstin-error')).toContainText('check character')
  await expect(profile.getByTestId('save-profile')).toBeDisabled()
  await profile.getByTestId('profile-gstin').fill(SELLER.gstin)
  await expect(profile.getByTestId('gstin-error')).toHaveCount(0)
  await expect(profile.getByTestId('profile-state')).toHaveAttribute('data-value', '29')  // filled from the GSTIN
  await profile.getByTestId('profile-legal-name').fill('E2E Foods Private Limited')
  await profile.getByTestId('profile-fssai').fill(SELLER.fssai)
  await profile.getByTestId('profile-address').fill('12 MG Road')
  await profile.getByTestId('profile-city').fill('Bengaluru')
  await profile.getByTestId('profile-pincode').fill('560001')
  await expect(owner.getByTestId('profile-preview')).toContainText(`GSTIN: ${SELLER.gstin}`)
  await expect(owner.getByTestId('profile-preview')).toContainText('Tax Invoice')
  await profile.getByLabel('Instead of “Total”').fill('Amount to pay')
  await expect(owner.getByTestId('profile-preview')).toContainText('Amount to pay')
  await profile.getByTestId('see-on-paper').click()                    // the real page, before anything is saved
  const paper = owner.getByTestId('bill-paper')
  for (const size of ['A4 page', 'Receipt roll']) {
    await paper.getByRole('button', { name: size }).click()
    await expect(paper.getByRole('link', { name: 'Open to print' })).toHaveAttribute('href', /^blob:/)
  }
  await owner.keyboard.press('Escape')
  await expect(profile.getByTestId('see-on-paper')).toBeFocused()
  await profile.getByTestId('save-profile').click()
  await expect(owner.locator('.staff-toast.success')).toContainText('Legal profile saved')

  await owner.locator('.staff-settings-links').getByText('Restaurant identity').click()
  await owner.getByLabel('Choose a logo').setInputFiles({ name: 'logo.png', mimeType: 'image/png', buffer: LOGO })
  await expect.poll(() => loaded(owner.getByAltText('Your logo'))).toBe(true)

  await owner.locator('.staff-settings-links').getByText('Tax and billing').click()
  const settings = owner.getByTestId('billing-settings')
  await expect(owner.getByTestId('billing-missing')).not.toContainText('legal profile')
  await expect(toggle).toBeDisabled()                                   // still: no default tax category
  await pick(settings.getByTestId('default-tax-category'), { label: 'Most restaurants: 5%' })
  await settings.getByTestId('save-billing-settings').click()
  await expect(owner.getByTestId('billing-missing')).toHaveCount(0)
  await expect(settings.getByTestId('next-invoice-number')).toHaveText(/Next bill: INV\/\d{4}\/000001/)
  expect((await config()).billing.mode).toBe('EXTERNAL')
  await toggle.click()
  await owner.getByRole('alertdialog').getByRole('button', { name: 'Use DineBridge billing', exact: true }).click()
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  expect((await config()).billing).toMatchObject({ mode: 'DINEBRIDGE', prices_include_tax: false, legal: { gstin: SELLER.gstin, fssai_number: SELLER.fssai } })
})

test('a cashier sees the estimate, issues bill 000001, takes UPI and cash, and the table closes', async ({ browser }) => {
  await servedTable(browser, 'T1', 'Paneer Tikka', 2)                   // 2 x 320.00 + 2.5% + 2.5% = 672.00
  const panel = await openTable(cashier, 'T1')
  await expect(panel.getByTestId('bill-title')).toHaveText('Estimate')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹672.00')
  await expect(panel.getByTestId('bill-tax-group')).toContainText('CGST @ 2.5%')
  await expect(cashier.locator('.billing-form')).toHaveCount(0)         // the external-bill form is gone
  await panel.getByTestId('start-checkout').click()
  await issueOnScreen(cashier, panel, '₹672.00')
  await expect(panel.getByTestId('bill-number')).toHaveText(/^INV\/\d{4}\/000001$/)
  await expect(panel.getByTestId('bill-title')).toHaveText('Tax Invoice')
  await expect(panel.locator('.bill-total')).toContainText('Amount to pay')
  await expect.poll(() => loaded(panel.locator('.bill-view > header img'))).toBe(true)
  await expect(panel.getByTestId('bill-due')).toHaveText('₹672.00')

  await panel.getByTestId('take-payment').click()
  const sheet = cashier.getByTestId('payment-sheet')
  await expect(sheet.getByTestId('payment-due')).toHaveText('₹672.00')
  const first = sheet.getByTestId('tender-row').nth(0)
  await first.getByTestId('tender-amount').fill('700')                  // more than is due is refused on the sheet
  await expect(sheet.getByTestId('payment-problem')).toContainText('₹28.00 more than is due')
  await expect(sheet.getByTestId('confirm-payment')).toBeDisabled()
  await pick(first.getByTestId('tender-method'), 'UPI_OFFLINE')
  await first.getByTestId('tender-amount').fill('500')
  await first.getByTestId('tender-reference').fill('UPI 4471')
  await expect(sheet.getByTestId('payment-left')).toHaveText('₹172.00 will still be due after this.')
  await expect(sheet.getByTestId('confirm-payment')).toHaveText('Record ₹500.00')
  await sheet.getByTestId('add-tender').click()
  const second = sheet.getByTestId('tender-row').nth(1)
  await expect(second.getByTestId('tender-amount')).toHaveValue('172.00')   // what is left, already filled in
  await pick(second.getByTestId('tender-method'), 'CASH')
  await sheet.getByTestId('cash-received').fill('200')
  await expect(sheet.getByTestId('cash-change')).toHaveText('Change to give back: ₹28.00')
  await expect(sheet.getByTestId('confirm-payment')).toHaveText('Record ₹672.00 and close table')
  // Two presses, one payment: every POST to /payments from this page is counted.
  const posts: string[] = []
  cashier.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/payments')) posts.push(request.headers()['idempotency-key'] || '') })
  const paid = cashier.waitForResponse(response => response.url().endsWith('/payments') && response.request().method() === 'POST')
  await sheet.getByTestId('confirm-payment').dblclick()
  expect((await paid).status()).toBe(201)

  await expect(cashier.getByTestId('visit-bill')).toHaveCount(0)        // the table closed with the payment
  await expect(cashier.locator('.table-card', { hasText: 'T1' }).locator('.table-status')).toHaveText('Available')
  expect(posts).toHaveLength(1)
  expect(posts[0]).toMatch(/^[0-9a-f-]{36}$/)
  const row = cashier.getByTestId('bill-row').filter({ hasText: '000001' })
  await expect(row).toContainText('Paid')
  await expect(row).toContainText('₹672.00')
  await row.click()                                                     // the paid bill, for a reprint
  await expect(cashier.getByTestId('bill-tenders')).toContainText('UPI UPI 4471500.00Cash172.00')
  await expect(cashier.getByTestId('bill-status')).toHaveText(/^PAID \d/)
  await expect(cashier.getByTestId('print-bill')).toHaveAttribute('href', /\/pdf\?template=THERMAL_80$/)
  await expect(cashier.getByTestId('download-bill')).toHaveAttribute('href', /\/pdf\?template=A4$/)
  await expect(cashier.getByTestId('credit-note')).toHaveCount(0)       // a cashier corrects nothing after payment
  await expect(cashier.getByTestId('reverse-payment')).toHaveCount(0)
  await cashier.getByRole('button', { name: 'Close dialog' }).click()
})

test('a manager cancels an issued bill and the cashier issues the next number', async ({ browser }) => {
  const order = await servedTable(browser, 'T2', 'Paneer Tikka', 1)
  const issued = await billByApi(manager, order.visit_id)
  expect(issued.invoice_number).toMatch(/000002$/)
  const panel = await openTable(manager, 'T2')
  await expect(panel.getByTestId('bill-number')).toHaveText(issued.invoice_number)
  await panel.getByTestId('void-bill').click()
  await expect(manager.getByTestId('void-dialog-submit')).toBeDisabled()   // not without a reason
  await manager.getByTestId('void-reason').fill('Guest asked for separate drinks')
  await manager.getByTestId('void-dialog-submit').click()
  await expect(panel.getByTestId('bill-title')).toHaveText('Estimate')  // back to an estimate, still in checkout
  await expect(panel.getByTestId('previous-bills')).toContainText(`${issued.invoice_number} · cancelled`)

  const till = await openTable(cashier, 'T2')
  await issueOnScreen(cashier, till, '₹336.00')
  await expect(till.getByTestId('bill-number')).toHaveText(/000003$/)   // consecutive: the cancelled number is not reused
  await expect(till.getByTestId('take-payment')).toBeVisible()
  await expect(till.getByTestId('void-bill')).toHaveCount(0)            // a cashier cannot cancel a bill; the manager's page offers it
  await expect(manager.getByTestId('visit-bill').getByTestId('void-bill')).toBeVisible()
  const cancelled = cashier.getByTestId('bill-row').filter({ hasText: '000002' })
  await expect(cancelled).toContainText('Cancelled')
  await cancelled.click()
  const dialog = cashier.getByRole('dialog')
  await expect(dialog.getByRole('link', { name: 'Download cancelled invoice' })).toHaveAttribute('href', new RegExp(issued.id))
  await expect(dialog.getByTestId('take-payment')).toHaveCount(0)
  await dialog.getByRole('button', { name: /Open replacement .*000003/ }).click()
  await expect(dialog.getByTestId('bill-number')).toHaveText(/000003$/)
  await dialog.getByRole('button', { name: 'Close dialog' }).click()
})

test('a discount and a voluntary service charge change the estimate, and can be taken off again', async ({ browser }) => {
  const base = `/api/v1/staff/outlets/${tenant.outlet_id}/billing-settings`
  const current = await (await owner.request.get(base)).json()
  expect((await call(owner, 'PATCH', base, { service_charge_enabled: true, service_charge_bp: 1000, acknowledge_service_charge_notice: true, expected_version: current.settings.version })).status()).toBe(200)
  await servedTable(browser, 'T3', 'Veg Biryani', 1)                    // 280.00
  const panel = await openTable(manager, 'T3')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹294.00')

  await panel.getByTestId('add-adjustment').click()
  const dialog = manager.getByTestId('adjustment-dialog')
  await pick(dialog.getByTestId('adjustment-kind'), 'BILL_DISCOUNT')
  await dialog.getByTestId('adjustment-value').fill('10')
  await dialog.getByTestId('adjustment-reason').fill('Regular guest')
  await manager.getByTestId('adjustment-dialog-submit').click()
  await expect(panel.getByTestId('bill-discount')).toHaveText('-28.00')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹265.00')   // 252.00 + 6.30 + 6.30 = 264.60, rounded

  await panel.getByTestId('add-adjustment').click()
  await pick(dialog.getByTestId('adjustment-kind'), 'SERVICE_CHARGE')
  await expect(dialog.getByTestId('service-charge-agreed')).toContainText('only if the guest has agreed')
  await manager.getByTestId('adjustment-dialog-submit').click()
  await expect(panel.getByTestId('bill-service-charge')).toHaveText('25.20')
  await expect(panel.getByTestId('bill-total')).toHaveText('₹291.00')   // 277.20 + 6.93 + 6.93 = 291.06, rounded

  await panel.getByTestId('adjustment-row').filter({ hasText: 'Service charge' }).getByTestId('remove-adjustment').click()
  await expect(panel.getByTestId('bill-service-charge')).toHaveCount(0)
  await expect(panel.getByTestId('bill-total')).toHaveText('₹265.00')
})

test('the bill panel fits a phone: thumb-sized actions and no sideways scroll', async () => {
  await cashier.setViewportSize(PHONE)
  const panel = await openTable(cashier, 'T3')
  await expectTapTarget(panel.getByTestId('start-checkout'))
  await expectTapTarget(panel.getByTestId('add-adjustment'))            // for a cashier: the service charge only
  await expectNoSidewaysScroll(cashier)
  await panel.getByTestId('start-checkout').click()
  await expectTapTarget(panel.getByTestId('issue-bill'))
  await issueOnScreen(cashier, panel, '₹265.00')
  await expectTapTarget(panel.getByTestId('take-payment'))
  await expectTapTarget(panel.getByTestId('print-bill'))
  await expectTapTarget(panel.getByTestId('download-bill'))
  await panel.getByTestId('take-payment').click()
  await expectTapTarget(cashier.getByTestId('confirm-payment'))
  await expectTapTarget(cashier.getByTestId('add-tender'))
  await expectNoSidewaysScroll(cashier)
  await cashier.keyboard.press('Escape')

  const row = cashier.getByTestId('bill-row').filter({ hasText: 'T3' }).first()
  await row.click()
  const billDialog = cashier.getByRole('dialog', { name: /^Bill / })
  await billDialog.getByTestId('take-payment').click()
  await cashier.keyboard.press('Escape')
  await expect(cashier.getByTestId('payment-sheet')).toBeHidden()
  await expect(billDialog).toBeVisible()
  await expect(billDialog.getByTestId('take-payment')).toBeFocused()
  await cashier.keyboard.press('Escape')
  await expect(billDialog).toBeHidden()
  await expect(row).toBeFocused()
})
