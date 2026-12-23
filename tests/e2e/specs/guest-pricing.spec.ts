import { expect, test } from '@playwright/test'
import { demoConfig, demoMenu } from '../../../frontend/apps/guest-portal/demo'

test('the basket prices one quantity burst and requires review after tax changes', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.addInitScript(() => Object.defineProperty(window, 'EventSource', { value: undefined }))
  await page.route('https://images.unsplash.com/**', route => route.abort())
  const responses: Record<string, unknown> = {
    access: { outlet_id: 'sample', access_id: 'guest', table_label: 'T1' },
    config: demoConfig,
    menu: demoMenu,
    table: { table_label: 'T1', visit: null, requests: [], orders: [] },
    csrf: { csrf_token: 'test' },
  }
  const quotes: number[] = []
  let revision = 'a'.repeat(64)
  let submitted = ''
  await page.route('**/api/v1/**', route => {
    const request = route.request()
    const key = new URL(request.url()).pathname.split('/').pop()!
    if (key === 'quote') {
      const line = request.postDataJSON().lines[0]
      expect(line.notes).toBeUndefined()
      quotes.push(line.quantity)
      const subtotal = 44900 * line.quantity
      const rate = submitted ? 1800 : 500
      const half = Math.round(subtotal * rate / 20000)
      return route.fulfill({ json: {
        revision, subtotal_paise: subtotal, rates_bp: [rate], cgst_paise: half, sgst_paise: half,
        utgst_paise: 0, round_off_paise: 0, total_paise: subtotal + half * 2,
      } })
    }
    if (key === 'orders') {
      submitted = request.postDataJSON().quote_revision
      revision = 'b'.repeat(64)
      return route.fulfill({ status: 409, json: { code: 'QUOTE_CHANGED', message: 'Review the new total.' } })
    }
    return route.fulfill({ json: responses[key] })
  })
  await page.goto('/menu?outlet=sample')
  const dish = page.locator('.dish-card').first()
  await dish.locator('.dish-bottom button').click()
  await page.locator('.header-cart').click()
  const checkout = page.locator('.checkout-button')
  await expect(checkout).toContainText('₹471.46')
  await page.locator('.cart-line .quantity button').last().dblclick()
  await expect(checkout).toContainText('₹1,414.36')
  expect(quotes).toEqual([1, 3])
  await page.locator('.basket-request').click()
  await page.getByRole('textbox').fill('Extra sauce')
  await page.getByText('Save request').click()
  await checkout.click()
  await expect(page.getByRole('alert')).toContainText('Review the new total')
  await expect(checkout).toContainText('₹1,589.46')
  expect(submitted).toBe('a'.repeat(64))
  expect(quotes).toEqual([1, 3, 3])
  await expect(page.locator('.basket-total')).toContainText('CGST (9%)')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
})
