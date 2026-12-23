import { expect, test } from '@playwright/test'

for (const width of [320, 1280]) {
  test(`password setup shows live requirements and matching at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 740 })
    await page.goto('/staff/setup?token=mock-setup')
    const password = page.getByLabel('New password', { exact: true })
    const repeat = page.getByLabel('Repeat password', { exact: true })
    const save = page.getByRole('button', { name: 'Save password' })
    const met = page.locator('.password-checks .met')
    await expect(save).toBeDisabled()
    await expect(met).toHaveCount(0)
    const input = 'abcdefghA1!'
    for (const [index, length] of [1, 8, 9, 10, 11].entries()) {
      await password.fill(input.slice(0, length))
      await expect(met).toHaveCount(index + 1)
    }
    await repeat.fill(input.slice(0, -1))
    await expect(page.getByRole('status')).toContainText('don’t match')
    await expect(save).toBeDisabled()
    await repeat.fill(input)
    await expect(page.getByRole('status')).toHaveText('Passwords match')
    await expect(save).toBeEnabled()
    await password.fill(input.slice(0, -1))
    await expect(met).toHaveCount(4)
    await expect(save).toBeDisabled()
    await expect(page.getByRole('status')).toContainText('don’t match')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  })
}

test('account keeps password fields in a dismissible dialog', async ({ page }) => {
  const responses: Record<string, object> = {
    me: { id: 'staff', full_name: 'Test waiter' },
    outlets: { outlets: [{ id: 'local', brand_name: 'Restaurant', name: 'Local', roles: ['WAITER'] }] },
    'my-tips': { amount_paise: 0, date: '2026-12-23' },
    tables: { tables: [] }, queue: { lines: [] }, 'service-requests': { requests: [] },
  }
  await page.route('**/api/v1/**', route => {
    const name = new URL(route.request().url()).pathname.split('/').pop()!
    return route.fulfill({ json: responses[name] ?? {} })
  })
  await page.goto('/staff/account')
  const trigger = page.getByRole('button', { name: 'Change password' })
  const current = page.getByLabel('Current password')
  const next = page.getByLabel('New password')
  await expect(trigger).toBeVisible()
  await expect(current).toHaveCount(0)
  await trigger.click()
  await expect(current).toBeFocused()
  await current.fill('example')
  await next.fill('abcdefghA1!')
  await expect(page.getByRole('button', { name: 'Save password' })).toBeEnabled()
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
  await page.setViewportSize({ width: 320, height: 740 })
  await trigger.click()
  await expect(current).toHaveValue('')
  await expect(next).toHaveValue('')
  expect(await page.locator('.staff-modal').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: 'Close dialog' }).click()
  await expect(current).toHaveCount(0)
})
