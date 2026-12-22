import { expect, test } from '@playwright/test'
import { call, closeAll, expectNoProblems, expectNoSidewaysScroll, guestPage, openView,
  orderByApi, seedTenant, staffPage } from '../support/world'

test.skip(process.env.E2E_GAMES !== '1', 'Requires GAMES_ENABLED=1.')
test.afterEach(expectNoProblems)
test.afterAll(closeAll)

test('two guests answer a quiz independently and the manager can end it from Floor', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager')
  expect((await call(manager, 'PATCH', `/api/v1/staff/outlets/${tenant.outlet_id}/games/settings`, {
    enabled: true, games: ['QUICK_QUIZ'],
  })).status()).toBe(200)
  const first = await guestPage(browser, tenant, 'T1')
  await orderByApi(first, tenant)
  const second = await guestPage(browser, tenant, 'T1')
  for (const guest of [first, second]) {
    await guest.getByTestId('play-tab').click()
    await expect(guest.getByTestId('my-nickname')).toBeVisible()
  }
  await first.getByTestId('start-QUICK_QUIZ').click()
  await second.getByTestId('join').click()
  await expect(first.getByTestId('scores').getByRole('listitem')).toHaveCount(2)
  await first.getByTestId('start').click()
  const one = first.getByTestId('quiz-question')
  const two = second.getByTestId('quiz-question')
  await expect(two).toContainText('Question 1 of 7')
  await expect(two.getByRole('heading')).toHaveText((await one.getByRole('heading').textContent())!)
  await one.getByRole('button').first().click()
  await expect(one).toContainText('Answer locked in')
  await expect(two).toContainText('1 of 2 answered')
  await expect(two).not.toContainText('Correct answer')
  await two.getByRole('button').last().click()
  await expect(one).toContainText('Correct answer:')
  await expect(two).toContainText('Correct answer:')
  await expectNoSidewaysScroll(first)

  await manager.reload()
  await openView(manager, 'Floor')
  const panel = manager.getByRole('region', { name: 'Table games' })
  await expect(panel).toContainText('T1 · Quick Quiz')
  await panel.getByRole('button', { name: 'End game' }).click()
  await manager.getByRole('alertdialog').getByRole('button', { name: 'End game', exact: true }).click()
  await expect(one).toHaveCount(0)
  for (const guest of [first, second]) {
    await expect(guest.getByTestId('result')).toContainText('The restaurant has ended this game.')
  }
  await expect(panel).toContainText('No live games.')
})
