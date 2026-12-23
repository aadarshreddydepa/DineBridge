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
