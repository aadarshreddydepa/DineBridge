import { createHmac, randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { allowOn, billByApi, call, closeAll, enableBilling, expectNoProblems,
  guestPage, openView, orderByApi, seedTenant, serveEverything, staffPage } from '../support/world'

test.skip(process.env.E2E_ONLINE_PAYMENTS !== '1', 'Requires the local payment-browser ASGI fixture.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('two phones share a bill paid through verified online captures', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  await enableBilling(owner, tenant)
  await openView(owner, 'Settings')
  await owner.locator('.staff-settings-links').getByText('Online payments').click()
  await owner.getByLabel('Account label').fill('Browser gateway')
  await owner.getByLabel('Razorpay Key ID').fill(`rzp_test_${randomUUID().replace(/-/g, '')}`)
  await owner.getByLabel('Razorpay Key Secret').fill(randomUUID())
  await owner.getByRole('button', { name: 'Connect Razorpay' }).click()
  const hook = await owner.getByLabel('Webhook URL').inputValue()
  const webhookSecret = await owner.getByLabel('Webhook secret shown once').inputValue()
  await owner.getByRole('button', { name: 'Hide webhook secret' }).click()
  await owner.getByLabel('Let guests pay online').check()
  await owner.getByRole('button', { name: 'Save payment settings' }).click()
  await expect(owner.getByText('Payment settings saved.')).toBeVisible()

  const manager = await staffPage(browser, tenant, 'manager')
  const payer = await guestPage(browser, tenant, 'T1')
  const observer = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(payer, tenant, { dish: 'Paneer Tikka', quantity: 1 })
  await serveEverything(manager, order)
  const bill = await billByApi(manager, order.visit_id)
  for (const guest of [payer, observer]) {
    await guest.reload()
    await guest.getByTestId('bill-tab').click({ timeout: 20_000 })
    await expect(guest.getByTestId('bill-number')).toHaveText(bill.invoice_number)
    allowOn(guest, /^401 GET \/api\/v1\/(table|events\/stream|access)$/)
  }

  await payer.route('https://checkout.razorpay.com/v1/checkout.js', route => route.fulfill({
    contentType: 'application/javascript',
    body: `window.Razorpay = class {
      constructor(options) { this.options = options; }
      on() {}
      open() {
        const el = document.createElement('div');
        el.setAttribute('data-testid', 'gateway-opened');
        el.dataset.order = this.options.order_id;
        document.body.appendChild(el);
        this.options.modal.ondismiss();
      }
    }`,
  }))

  async function notify(orderId: string, amount: number) {
    const body = JSON.stringify({ event: 'payment.captured', payload: { payment: { entity: {
      id: `pay_${randomUUID().replace(/-/g, '')}`, order_id: orderId, amount, method: 'upi', currency: 'INR', status: 'captured',
    } } } })
    const signature = createHmac('sha256', webhookSecret).update(body).digest('hex')
    const response = await owner.request.post(hook, {
      data: body, headers: { 'Content-Type': 'application/json', 'X-Razorpay-Signature': signature },
    })
    expect(response.status()).toBe(204)
  }

  await payer.getByLabel('Amount to pay in rupees').fill('100')
  await payer.getByRole('button', { name: 'Pay ₹100.00 online' }).click()
  const firstOrder = await payer.getByTestId('gateway-opened').getAttribute('data-order')
  expect(firstOrder).toBeTruthy()
  await notify(firstOrder!, 10000)
  await expect(payer.getByRole('region', { name: 'Online payment' })).toContainText('₹236.00')
  await expect(payer.getByTestId('bill-due')).toHaveText('₹236.00')
  await expect(observer.getByTestId('bill-status')).toHaveCount(0)   // a part of it: the bill is not paid yet

  await payer.getByLabel('Amount to pay in rupees').fill('236')
  await payer.getByRole('button', { name: 'Pay ₹236.00 online' }).click()
  await expect(payer.getByTestId('gateway-opened')).toHaveCount(2)
  const secondOrder = await payer.getByTestId('gateway-opened').last().getAttribute('data-order')
  expect(secondOrder).not.toEqual(firstOrder)
  await notify(secondOrder!, 23600)
  await expect(payer.getByTestId('bill-status')).toHaveText(/^PAID \d/)
  await expect(observer.getByTestId('bill-status')).toHaveText(/^PAID \d/)
  await expect(payer.getByTestId('bill-tenders')).toContainText('UPI online')
  const printed = await payer.request.get((await payer.getByTestId('guest-download-bill').getAttribute('href'))!)
  expect(printed.status()).toBe(200)
  const history = await call(manager, 'GET', `/api/v1/staff/outlets/${tenant.outlet_id}/online-payments`)
  expect((await history.json()).attempts.map((row: { status: string }) => row.status)).toEqual(['CAPTURED', 'CAPTURED'])
})
