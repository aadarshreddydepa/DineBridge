import { expect, test } from '@playwright/test'
import { call, closeAll, expectNoProblems, expectNoSidewaysScroll, expectTapTargets, guestPage, openView, orderByApi, seedTenant, staffPage } from '../support/world'

test.skip(process.env.E2E_GAMES !== '1', 'Requires an API started with GAMES_ENABLED=1.')
test.afterEach(() => expectNoProblems())
test.afterAll(closeAll)

test('a manager enables Pairs and two phones share a board without exposing it to another table', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager')
  const one = await guestPage(browser, tenant, 'T1')
  await expect(one.getByTestId('play-tab')).toHaveCount(0)

  await openView(manager, 'Settings')
  await manager.locator('.staff-settings-links').getByText('Games').click()
  await manager.getByRole('checkbox', { name: 'Enable table games' }).check()
  await manager.getByRole('button', { name: 'Save games settings' }).click()
  await expect(manager.getByRole('status', { name: '' }).filter({ hasText: 'Games settings saved.' })).toBeVisible()
  await orderByApi(one, tenant)
  const two = await guestPage(browser, tenant, 'T1')
  const other = await guestPage(browser, tenant, 'T2')
  await orderByApi(other, tenant)

  for (const guest of [one, two, other]) {
    await guest.getByTestId('play-tab').click()
    await expect(guest.getByTestId('my-nickname')).toBeVisible()
  }

  const created = one.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/v1/games/matches')
  await one.getByTestId('start-PAIRS').click()
  const match = await (await created).json()
  await two.getByTestId('join').click()
  await expect(one.getByTestId('scores').locator('li')).toHaveCount(2)
  await one.getByTestId('start').click()

  const board = one.getByTestId('pairs-board')
  await expect(board).toBeVisible()
  await expect(two.getByTestId('pairs-board')).toBeVisible()
  const mover = await board.getAttribute('data-my-turn') === '1' ? one : two
  await mover.getByTestId('pairs-card').first().click()
  await expect(one.getByTestId('pairs-card').first()).toHaveAttribute('data-state', 'open')
  await expect(two.getByTestId('pairs-card').first()).toHaveAttribute('data-state', 'open')
  await expectTapTargets(one, '[data-testid="pairs-board"] button')
  await expectNoSidewaysScroll(one)
  await expect(other.getByTestId('match')).toHaveCount(0)
  expect((await call(other, 'GET', `/api/v1/games/matches/${match.match_id}`)).status()).toBe(403)

  await one.getByRole('button', { name: 'Pause game' }).click()
  await expect(two.getByRole('status').filter({ hasText: 'Game paused' })).toBeVisible()
  await two.getByRole('button', { name: 'Resume game' }).click()
  await expect(one.getByTestId('pairs-card').first()).toHaveAttribute('data-state', 'open')

  await one.reload()
  await one.getByTestId('play-tab').click()
  await expect(one.getByTestId('pairs-board')).toBeVisible()
  await manager.getByRole('checkbox', { name: 'Enable table games' }).uncheck()
  await manager.getByRole('button', { name: 'Save games settings' }).click()
  await expect(one.getByTestId('play-tab')).toHaveCount(0, { timeout: 15_000 })
  await one.locator('.mobile-nav button', { hasText: 'Our table' }).click()
  await expect(one.getByTestId('table-orders')).toBeVisible()
})

test('two phones take turns in Four in a Row and see the same winning board', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager')
  expect((await call(manager, 'PATCH', `/api/v1/staff/outlets/${tenant.outlet_id}/games/settings`,
    { enabled: true, games: ['FOUR_IN_A_ROW'] })).status()).toBe(200)
  const one = await guestPage(browser, tenant, 'T1')
  await orderByApi(one, tenant)
  const two = await guestPage(browser, tenant, 'T1')
  for (const guest of [one, two]) {
    await guest.getByTestId('play-tab').click()
    await expect(guest.getByTestId('my-nickname')).toBeVisible()
  }
  await one.getByTestId('start-FOUR_IN_A_ROW').click()
  await two.getByTestId('join').click()
  await one.getByTestId('start').click()
  await expect(one.getByRole('table', { name: 'Four in a Row board' })).toBeVisible()
  await expect(two.getByRole('table', { name: 'Four in a Row board' })).toBeVisible()
  const starts = await one.getByTestId('turn').textContent()
  const [filled, rings] = starts?.includes('Your turn') ? [one, two] : [two, one]
  for (let move = 0; move < 7; move++) {
    const mover = move % 2 === 0 ? filled : rings
    await mover.getByRole('button', { name: `Drop in column ${move % 2 + 1}` }).click()
  }
  await expect(filled.getByTestId('result')).toContainText('You win')
  await expect(rings.getByTestId('result')).toContainText('wins')
  await expect(rings.getByRole('img', { name: 'Filled disc', exact: true })).toHaveCount(4)
  await expectNoSidewaysScroll(filled)
})
