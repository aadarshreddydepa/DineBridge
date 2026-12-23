import { expect, test } from '@playwright/test'
import { mockWaiter } from '../support/mockWaiter'

test('waiter view skips the game count and game requests even when games are enabled', async ({ page }) => {
  await mockWaiter(page)
  const games: string[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname.endsWith('/games')) games.push(request.url())
  })
  await page.goto('/staff/waiter')
  await expect(page.getByTestId('off-duty')).toBeVisible()
  await expect(page.getByText(/Live table games/)).toHaveCount(0)
  expect(games).toEqual([])
})
