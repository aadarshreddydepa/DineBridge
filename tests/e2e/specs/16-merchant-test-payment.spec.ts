import { createHmac, randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { call, closeAll, expectNoProblems, openView, seedTenant, staffPage } from '../support/world'

test.skip(process.env.E2E_ONLINE_PAYMENTS !== '1', 'Requires the local payment-browser ASGI fixture.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('an owner verifies a sandbox checkout before enabling guest payments', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  const secret = randomUUID()
  await openView(owner, 'Settings')
  await owner.locator('.staff-settings-links').getByText('Online payments').click()
  await owner.getByLabel('Account label').fill('Merchant test gateway')
  await owner.getByLabel('Razorpay Key ID').fill(`rzp_test_${randomUUID().replace(/-/g, '')}`)
  await owner.getByLabel('Razorpay Key Secret').fill(secret)
  await owner.getByRole('button', { name: 'Connect Razorpay' }).click()
  const webhook = await owner.getByLabel('Webhook URL').inputValue()
  const webhookSecret = await owner.getByLabel('Webhook secret shown once').inputValue()
  await expect(owner.getByLabel('Let guests pay online')).not.toBeChecked()

  await owner.route('https://checkout.razorpay.com/v1/checkout.js', route => route.fulfill({
    contentType: 'application/javascript',
    body: `window.Razorpay = class {
      constructor(options) { this.options = options; }
      on() {}
      open() {
        document.body.dataset.testOrder = this.options.order_id;
        document.body.dataset.testAmount = this.options.amount;
        window.completeMerchantTest = result => this.options.handler(result);
      }
    }`,
  }))

  const check = owner.getByRole('region', { name: 'Merchant test payment' })
  await check.getByRole('button', { name: 'Start ₹1 test payment' }).click()
  await expect(owner.locator('body')).toHaveAttribute('data-test-amount', '100')
  const order = await owner.locator('body').getAttribute('data-test-order')
  expect(order).toBeTruthy()
  const payment = `pay_${randomUUID().replace(/-/g, '')}`
  const body = JSON.stringify({ event: 'payment.captured', payload: { payment: { entity: {
    id: payment, order_id: order, amount: 100, method: 'upi', currency: 'INR', status: 'captured',
  } } } })
  const signature = createHmac('sha256', webhookSecret).update(body).digest('hex')
  const notification = await owner.request.post(webhook, {
    data: body, headers: { 'Content-Type': 'application/json', 'X-Razorpay-Signature': signature },
  })
  expect(notification.status()).toBe(204)
  await expect(check.getByText('Payment capture · Verified')).toBeVisible()
  await expect(check.getByText('Signed payment webhook · Received')).toBeVisible()
  await expect(check.getByText('Browser confirmation · Waiting')).toBeVisible()

  const result = { razorpay_order_id: order, razorpay_payment_id: payment,
    razorpay_signature: createHmac('sha256', secret).update(`${order}|${payment}`).digest('hex') }
  await owner.evaluate(data => {
    const testWindow = window as unknown as { completeMerchantTest: (callback: typeof data) => void }
    testWindow.completeMerchantTest(data)
  }, result)
  await expect(check.getByText('Browser confirmation · Verified')).toBeVisible()
  await expect(check.getByText(order!)).toBeVisible()
  const history = await call(owner, 'GET', `/api/v1/staff/outlets/${tenant.outlet_id}/online-payments`)
  expect((await history.json()).attempts).toEqual([])
})
