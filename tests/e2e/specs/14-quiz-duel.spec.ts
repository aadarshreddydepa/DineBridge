import { expect, test } from '@playwright/test'
import { closeAll, expectNoProblems, expectNoSidewaysScroll, guestPage, openView,
  orderByApi, seedTenant, staffPage } from '../support/world'

test.skip(process.env.E2E_GAMES !== '1', 'Requires GAMES_ENABLED=1.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('two tables opt in, play a round, and a manager can moderate either table', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager')
  await openView(manager, 'Settings')
  await manager.locator('.staff-settings-links').getByText('Games').click()
  await manager.getByLabel('Enable table games').check()
  await manager.getByLabel('Allow table against table').check()
  await manager.getByLabel('Offer Quiz Duel').check()
  await manager.getByRole('button', { name: 'Save games settings' }).click()
  await expect(manager.getByText('Games settings saved.')).toBeVisible()

  const first = await guestPage(browser, tenant, 'T1')
  const second = await guestPage(browser, tenant, 'T2')
  await orderByApi(first, tenant)
  await orderByApi(second, tenant)
  for (const guest of [first, second]) {
    await guest.getByTestId('play-tab').click()
    await expect(guest.getByRole('region', { name: 'Quiz Duel challenges' })).toBeVisible()
  }
  await first.getByRole('button', { name: 'Challenge another table' }).click()
  await expect(first.getByText('Waiting for another table to accept.')).toBeVisible()
  await second.getByRole('button', { name: 'Accept', exact: true }).click()

  await first.getByTestId('join').click()
  await expect(first.getByTestId('scores').getByRole('listitem')).toHaveCount(1)
  await second.getByTestId('join').click()
  const one = first.getByTestId('quiz-question')
  const two = second.getByTestId('quiz-question')
  await expect(one).toContainText('Question 1 of 5')
  await expect(two.getByRole('heading')).toHaveText((await one.getByRole('heading').textContent())!)
  await one.getByRole('button').first().click()
  await expect(two.getByRole('list', { name: 'Team scores' })).toContainText('1 of 1 answered')
  await expect(two.getByRole('list', { name: 'Your team’s votes' })).toHaveCount(0)
  await expect(two.getByText(/Correct answer/)).toHaveCount(0)
  await two.getByRole('button').last().click()
  await expect(one).toContainText('Correct answer:')
  await expect(two).toContainText('Correct answer:')
  await expectNoSidewaysScroll(first)

  await openView(manager, 'Floor')
  const panel = manager.getByRole('region', { name: 'Table games' })
  await expect(panel).toContainText('T1 and T2: Quiz Duel')
  await panel.getByRole('button', { name: 'Remove T2 from games' }).click()
  await manager.getByRole('alertdialog').getByRole('button', { name: 'Remove from games', exact: true }).click()
  await expect(first.getByTestId('result')).toContainText('The restaurant has ended this game.')
  await expect(second.getByTestId('games-off')).toContainText('Games are not available at this table.')
  await expect(panel).toContainText('No live games.')
})
