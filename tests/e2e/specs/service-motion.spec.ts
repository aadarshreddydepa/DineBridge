import { expect, test, type Page } from '@playwright/test'
import { mockWaiter } from '../support/mockWaiter'

const time = new Date().toISOString()
const line = (n: number) => ({
  line_id: `l${n}`, order_id: `o${n}`, table_label: `T${n}`, display_ref: `T${n}-1-1`, released_at: time, seen_at: time,
  item_name: 'Coffee', variant_name: 'Regular', notes: '', modifiers: [], queued_qty: 0, preparing_qty: 1, ready_qty: 0,
  estimate_max_minutes: 10,
})

// A kitchen with three tickets, whose first ticket leaves for the pass on the first tap.
// Each later tap brings in one new order. There is no live connection: every stream is refused.
async function openKitchen(page: Page) {
  const queue = { lines: [1, 2, 3].map(line) }
  const tasks = { timings: {}, deliveries: [] as object[] }
  await mockWaiter(page, {
    outlets: { outlets: [{ id: 'local', brand_name: 'Restaurant', name: 'Local', roles: ['KITCHEN'] }] }, queue, tasks,
  })
  let taps = 0
  await page.route('**/progress', route => {
    if (taps++) queue.lines.push(line(8 + taps))
    else {
      queue.lines.shift()
      tasks.deliveries.push({ id: 'd', table_label: 'T1', created_at: time, lines: [{ ready_qty: 1, item_name: 'Coffee' }] })
    }
    return route.fulfill({ json: { moved: [], revision: 2 } })
  })
  await page.goto('/staff/kitchen')
  await expect(page.getByTestId('ticket')).toHaveCount(3)
  await settled(page)   // AutoAnimate has measured where everything is
  // Slower than in the app, so that what happens during a movement does not depend on this machine.
  const devtools = await page.context().newCDPSession(page)
  await devtools.send('Animation.enable')
  await devtools.send('Animation.setPlaybackRate', { playbackRate: 0.4 })
}
const settled = (page: Page) => page.waitForTimeout(1_000)

// Every frame from now on: where each ticket is, how wide, and how solid.
const record = (page: Page) => page.evaluate(() => {
  const frames: Record<string, { x: number; width: number; opacity: number }>[] = []
  Object.assign(window, { frames })
  const next = () => {
    frames.push(Object.fromEntries([...document.querySelectorAll('.kds-ticket')].map(ticket => {
      const { x, width } = ticket.getBoundingClientRect()
      return [ticket.querySelector('.kds-table')!.textContent, { x, width, opacity: Number(getComputedStyle(ticket).opacity) }]
    })))
    requestAnimationFrame(next)
  }
  next()
})
type Frame = Record<string, { x: number; width: number; opacity: number } | undefined>
const recorded = (page: Page) => page.evaluate(() => (window as unknown as { frames: unknown }).frames as Frame[])
const finish = (page: Page) => page.getByTestId('ticket-all').first().click()

test('the other tickets glide into the gap, at their final size, when one goes to the pass', async ({ page }) => {
  await openKitchen(page)
  await record(page)
  await finish(page)
  await expect(page.getByTestId('pass')).toBeVisible()
  await settled(page)
  const second = (await recorded(page)).filter(frame => !frame.T1).map(frame => frame.T2!)
  const end = second.at(-1)!
  expect(second[0].x).toBeGreaterThan(end.x + 50)            // it starts out where it was
  expect(new Set(second.map(({ x }) => x)).size).toBeGreaterThan(2)   // and passes through places in between
  expect(new Set(second.map(({ width }) => Math.round(width))).size).toBe(1)
})

test('orders that arrive while others are moving never blink later', async ({ page }) => {
  // Tall enough that the page never grows: growing makes AutoAnimate measure again, which hides the blink.
  await page.setViewportSize({ width: 1440, height: 1400 })
  await openKitchen(page)
  await finish(page)
  await expect(page.getByTestId('pass')).toBeVisible()
  await page.getByTestId('ticket-all').last().dispatchEvent('click')   // at once: T10 arrives while T2 and T3 still glide
  await expect(page.getByTestId('ticket').filter({ hasText: 'T10' })).toBeVisible()
  await settled(page)
  await record(page)
  await finish(page)   // T11
  await expect(page.getByTestId('ticket')).toHaveCount(4)
  await settled(page)
  expect(Math.min(...(await recorded(page)).flatMap(frame => ['T2', 'T3', 'T10'].map(label => frame[label]!.opacity)))).toBe(1)
})

test('with reduced motion the tickets are simply in their new place', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await openKitchen(page)
  await record(page)
  await finish(page)
  await expect(page.getByTestId('pass')).toBeVisible()
  await settled(page)
  expect(new Set((await recorded(page)).filter(frame => !frame.T1).map(frame => frame.T2!.x)).size).toBe(1)
})

test('without a live connection the notice stays put, so the board does not hop at every retry', async ({ page }) => {
  await openKitchen(page)
  await expect(page.locator('.workspace-polling')).toBeVisible()
  await page.evaluate(() => {
    const seen = { gone: 0 }
    Object.assign(window, { seen })
    new MutationObserver(() => { if (!document.querySelector('.workspace-polling')) seen.gone += 1 }).observe(document.body, { childList: true, subtree: true })
  })
  await page.waitForRequest('**/events/stream')
  await settled(page)
  expect(await page.evaluate(() => (window as unknown as { seen: { gone: number } }).seen.gone)).toBe(0)
})
