import { expect, test } from '@playwright/test'
import { mockWaiter } from '../support/mockWaiter'

for (const width of [320, 768, 1440]) {
  test(`Settings opens Games directly and retains drafts at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 })
    await mockWaiter(page, {
      me: { id: 'manager', full_name: 'Manager', games_enabled: true },
      outlets: { outlets: [{ id: 'local', brand_name: 'Local Restaurant', name: 'Hyderabad', roles: ['OWNER'] }] },
      config: { display_name: 'Local Restaurant', primary_color: '#234567', accent_color: '#abcdef', ordering_enabled: true },
      games: { settings: { enabled: false, games: ['PAIRS'], quiet_hours: [], version: 1 } },
    })
    await page.goto('/admin/settings#games-settings-heading')
    const nav = page.getByRole('navigation', { name: 'Settings sections' })
    const games = page.getByLabel('Enable table games')
    await expect(games).toBeInViewport()
    await expect(nav.locator('[aria-current]')).toHaveText('Games')
    await expect(nav.getByText('Online payments')).toHaveCount(0)
    await expect(page.locator('.staff-settings .staff-panel:visible')).toHaveCount(1)
    if (width === 1440) await page.locator('.staff-topbar .theme-toggle').click()
    await games.check()
    await expect(page.locator('html')).toHaveJSProperty('scrollWidth', width)
    await nav.getByText('Restaurant identity').click()
    await page.getByLabel('Display name').fill('Draft')
    await nav.getByText('Ordering').click()
    await expect(page.getByRole('switch', { name: 'Accept new orders' })).toBeVisible()
    await page.goBack()
    await expect(page.getByLabel('Display name')).toHaveValue('Draft')
    await nav.getByText('Games').click()
    await expect(games).toBeChecked()
    await expect(nav).toBeInViewport()
  })
}
