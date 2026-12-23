import { execSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test'

// What `manage.py seed_e2e_tenant` prints: a fresh restaurant for one spec file.
export type Tenant = {
  tenant_slug: string; outlet_id: string; password: string
  staff: Record<'owner' | 'manager' | 'waiter' | 'waiter2' | 'kitchen' | 'cashier' | 'former', { email: string; full_name: string; id: string }>
  tables: { label: string; id: string; qr_path: string }[]
  dishes: string[]
}
export type Role = keyof Tenant['staff']
type Session = Awaited<ReturnType<BrowserContext['storageState']>>

export const PHONE = { width: 390, height: 844 }
export const DESKTOP = { width: 1280, height: 800 }
const REPO = path.resolve(__dirname, '../../..')
const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'

// Every context is made here, so each one has the base URL whatever the runner's defaults are,
// and each one is closed again: the browser outlives a spec file, and a page left open keeps
// polling and holding an event stream while the next file runs.
const opened: BrowserContext[] = []
export async function newContext(browser: Browser, viewport = DESKTOP, storageState?: Session): Promise<BrowserContext> {
  const phone = viewport.width < 600
  const context = await browser.newContext({ baseURL: BASE_URL, viewport, isMobile: phone, hasTouch: phone, storageState })
  // Exercise the product on the local stack without depending on the Google Fonts CDN.
  await context.route('https://fonts.googleapis.com/**', route => route.fulfill({ contentType: 'text/css', body: '' }))
  opened.push(context)
  return context
}
// The person puts this phone away. For a guest whose access a test has ended: the page goes on
// to be refused once or twice more (its stream reconnects), and that belongs to no later test.
export async function leave(page: Page) {
  const context = page.context()
  opened.splice(opened.indexOf(context), 1)
  await context.close()
}
// For afterAll of every spec file.
export async function closeAll() {
  await Promise.all(opened.splice(0).map(context => context.close()))
}

// Each spec file seeds its own restaurant in beforeAll, so no spec depends on another's leftovers
// and no account meets an earlier run's login limit.
export function seedTenant(options: { withoutBilling?: boolean } = {}): Tenant {
  const command = process.env.E2E_SEED_COMMAND || 'docker compose run --rm -T -e E2E_SEED=1 ops python manage.py seed_e2e_tenant'
  const output = execSync(command + (options.withoutBilling ? ' --without-billing' : ''), { cwd: REPO, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] })
  return JSON.parse(output.slice(output.indexOf('{'))) as Tenant
}

export const tableOf = (tenant: Tenant, label: string) => tenant.tables.find(table => table.label === label)!

// Everything that went wrong on any page of the running test: uncaught page errors, console
// errors, requests that failed, and every 4xx or 5xx answer to a request the page itself made
// (requests the helpers make through `call` are checked where they are made). Each spec asserts in
// afterEach, through `expectNoProblems()`, that there were none. A refusal a test provokes on purpose is named in that
// test with `allowOn(page, ...)`, for the one page it is provoked on: nothing is allowed by default,
// and the same refusal on any other page still fails the test.
const problems: { page: Page; text: string }[] = []
const allowed: { page: Page; pattern: RegExp }[] = []
// Patterns are matched against lines like "401 GET /api/v1/table" or "console: ...".
export function allowOn(page: Page, ...patterns: RegExp[]) { allowed.push(...patterns.map(pattern => ({ page, pattern }))) }
// For afterEach. Nothing is cleared before a test, so what a page opened in beforeAll ran into
// while it loaded is reported by the first test of its file.
export function expectNoProblems() {
  const unexpected = problems.filter(problem => !allowed.some(entry => entry.page === problem.page && entry.pattern.test(problem.text))).map(problem => problem.text)
  problems.length = 0; allowed.length = 0
  expect(unexpected, 'page errors, console errors, failed requests and 4xx/5xx answers nobody asked for').toEqual([])
}
const pathOf = (url: string) => new URL(url).pathname.replace(/\/q\/.+/, '/q/<token>')
export function watch(page: Page) {
  const note = (text: string) => problems.push({ page, text })
  page.on('pageerror', error => note(`pageerror: ${error.message}`))
  page.on('console', message => {
    // Chromium also logs every failed response as a console error; the response listener has those.
    if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) note(`console: ${message.text()}`)
  })
  page.on('response', response => { if (response.status() >= 400) note(`${response.status()} ${response.request().method()} ${pathOf(response.url())}`) })
  page.on('requestfailed', request => {
    // ERR_ABORTED is the page cancelling its own request: a navigation, a reload, or an event
    // stream it closes to open a new one. Anything else (refused, reset, timed out) is a problem.
    const reason = request.failure()?.errorText || 'failed'
    if (reason !== 'net::ERR_ABORTED') note(`requestfailed: ${reason} ${request.method()} ${pathOf(request.url())}`)
  })
}
// A page with no session and no table access, for the tests that sign in through the form.
export async function blankPage(browser: Browser, viewport = DESKTOP): Promise<Page> {
  const page = await (await newContext(browser, viewport)).newPage()
  watch(page)
  return page
}
// Counts the tones the page plays (each alert is two oscillators), as the phase 2 browser run did.
const countBeeps = () => {
  const w = window as unknown as { __beeps: number }
  w.__beeps = 0
  const Context = window.AudioContext
  if (!Context) return
  const original = Context.prototype.createOscillator
  Context.prototype.createOscillator = function () { w.__beeps += 1; return original.apply(this) }
}
export const beeps = (page: Page) => page.evaluate(() => (window as unknown as { __beeps: number }).__beeps)

async function csrf(page: Page) {
  return (await (await page.request.get('/api/v1/csrf')).json()).csrf_token as string
}

// A signed-in staff browser on the portal. Signs in through the API once per person per restaurant
// and keeps the session's cookies: the API allows 20 sign-ins a minute per address and 10 per
// account in 15 minutes, so a second page for the same person reuses the first one's session.
const sessions = new Map<string, Session>()
export async function staffPage(browser: Browser, tenant: Tenant, role: Role, viewport = DESKTOP): Promise<Page> {
  const key = `${tenant.tenant_slug}:${role}`
  const context = await newContext(browser, viewport, sessions.get(key))
  await context.addInitScript(countBeeps)
  const page = await context.newPage()
  watch(page)
  if (!sessions.has(key)) {
    const login = await page.request.post('/api/v1/staff/login', {
      data: { email: tenant.staff[role].email, password: tenant.password }, headers: { 'X-CSRFToken': await csrf(page) },
    })
    expect(login.status(), `sign-in of ${role}`).toBe(200)
    sessions.set(key, await context.storageState())
  }
  await page.goto('/staff')
  // The portal draws its shell only after it has asked who is signed in and for which outlets.
  await page.locator('.staff-app, [data-testid="no-access"]').first().waitFor()
  return page
}

// A guest's phone that has scanned the table's QR code and sees the menu.
export async function guestPage(browser: Browser, tenant: Tenant, label: string): Promise<Page> {
  const context = await newContext(browser, PHONE)
  await context.addInitScript(outlet => sessionStorage.setItem(`dinebridge:intro:${outlet}`, '1'), tenant.outlet_id)  // no welcome animation
  const page = await context.newPage()
  watch(page)
  // /q/<token> sets the table cookie and answers 302 to FRONTEND_URL/menu?outlet=... . On a
  // developer's machine FRONTEND_URL is often the LAN address real phones use, which this browser
  // must not follow: the scan is made here without following it, and the page opens the same path
  // on the address under test, where the cookie now is.
  const scan = await page.request.get(tableOf(tenant, label).qr_path, { maxRedirects: 0 })
  expect(scan.status(), `scan of ${label}`).toBe(302)
  const target = new URL(scan.headers()['location'])
  expect(target.pathname).toBe('/menu')
  await page.goto(target.pathname + target.search)
  await page.waitForSelector('.dish-card')
  return page
}

// Any API call as the person or guest of `page`. Returns the response; the caller checks the status.
export async function call(page: Page, method: 'GET' | 'POST' | 'PUT' | 'PATCH', url: string, data?: unknown, headers: Record<string, string> = {}) {
  if (method === 'GET') return page.request.get(url)
  return page.request.fetch(url, { method, data: data ?? {}, headers: { 'X-CSRFToken': await csrf(page), ...headers } })
}

// A guest's order without the UI (the UI path is tested once, in 01-baseline). Returns the order.
export async function orderByApi(guest: Page, tenant: Tenant, options: { dish?: string; quantity?: number; notes?: string; expectStatus?: number } = {}) {
  const menu = await (await guest.request.get(`/api/v1/outlets/${tenant.outlet_id}/menu`)).json()
  const items = menu.categories.flatMap((category: { items: { name: string; variants: { offering_id: string; version: number; price_paise: number }[] }[] }) => category.items)
  const variant = items.find((item: { name: string }) => item.name === (options.dish || tenant.dishes[0])).variants[0]
  const response = await call(guest, 'POST', '/api/v1/orders', {
    lines: [{ offering_id: variant.offering_id, quantity: options.quantity ?? 1, expected_version: variant.version, expected_price_paise: variant.price_paise, option_ids: [], notes: options.notes ?? '' }],
  }, { 'Idempotency-Key': randomUUID() })
  expect(response.status(), 'guest order').toBe(options.expectStatus ?? 201)
  return response.json()
}

// The kitchen makes every line of an order ready, as `staff` (an owner, manager or kitchen page).
export async function makeReady(staff: Page, order: { id: string }) {
  for (const to_state of ['PREPARING', 'READY']) {
    expect((await call(staff, 'POST', `/api/v1/staff/orders/${order.id}/progress`, { to_state })).status()).toBe(200)
  }
}

export async function setGate(manager: Page, tenant: Tenant, visit_gate: 'NONE' | 'ACCEPT_FIRST_ORDER' | 'STAFF_OPENS') {
  expect((await call(manager, 'PATCH', `/api/v1/staff/outlets/${tenant.outlet_id}/ordering`, { visit_gate })).status()).toBe(200)
}

export async function goOnDuty(staff: Page, tenant: Tenant, tables: string[] = []) {
  expect((await call(staff, 'PUT', `/api/v1/staff/outlets/${tenant.outlet_id}/duty`, { on_duty: true })).status()).toBe(200)
  const me = (await (await staff.request.get('/api/v1/staff/me')).json()).id
  for (const label of tables) {
    expect((await call(staff, 'PUT', `/api/v1/staff/tables/${tableOf(tenant, label).id}/waiter`, { user_id: me })).status()).toBe(200)
  }
}

// The seller every billing spec uses. The GSTIN is well formed (state 29, a valid check character) and belongs to nobody.
export const SELLER = { gstin: '29ABCDE1234F1ZW', fssai: '12345678901234' }

// Make DineBridge the outlet's billing system without the screens (08-billing does it through
// them once): a legal profile, the 5% category as the default, then the switch. `owner` is an owner's page.
export async function enableBilling(owner: Page, tenant: Tenant, settings: Record<string, unknown> = {}) {
  const base = `/api/v1/staff/outlets/${tenant.outlet_id}`
  const profile = await call(owner, 'PUT', `${base}/legal-profile`, {
    registration_type: 'REGULAR', legal_name: 'E2E Foods Private Limited', trade_name: 'E2E Kitchen', gstin: SELLER.gstin, pan: 'ABCDE1234F',
    fssai_number: SELLER.fssai, address_line1: '12 MG Road', address_line2: '', city: 'Bengaluru', state_code: '29', pincode: '560001',
    phone: '', email: '', certificates: [], bill_header: '', bill_footer: '', bill_logo_asset_id: null, serves_alcohol: false, expected_version: 1,
  })
  expect(profile.status(), 'legal profile').toBe(200)
  const current = await (await owner.request.get(`${base}/billing-settings`)).json()
  const gst5 = current.tax_categories.find((category: { code: string }) => category.code === 'GST5').id
  const switched = await call(owner, 'PATCH', `${base}/billing-settings`, { default_tax_category_id: gst5, billing_mode: 'DINEBRIDGE', ...settings, expected_version: current.settings.version })
  expect(switched.status(), 'billing switched on').toBe(200)
}

// Kitchen and floor in one go: every unit of the order made, then carried to the table, as `staff`
// (an owner's or manager's page). A bill can be issued only when nothing is left to serve.
export async function serveEverything(staff: Page, order: { id: string; visit_id: string }) {
  await makeReady(staff, order)
  const detail = await (await staff.request.get(`/api/v1/staff/visits/${order.visit_id}/orders`)).json()
  const lines = detail.orders.flatMap((entry: { lines: { id: string; ready_qty: number; revision: number }[] }) => entry.lines)
  for (const line of lines) {
    if (!line.ready_qty) continue
    expect((await call(staff, 'PATCH', `/api/v1/staff/lines/${line.id}/progress`, { to_state: 'SERVED', quantity: line.ready_qty, expected_revision: line.revision })).status(), 'served').toBe(200)
  }
}

// Start checkout and issue the visit's bill for exactly what the estimate says. Returns the bill.
export async function billByApi(staff: Page, visitId: string): Promise<{ id: string; invoice_number: string; total_paise: number; due_paise: number }> {
  expect((await call(staff, 'POST', `/api/v1/staff/visits/${visitId}/checkout`)).status(), 'checkout').toBe(200)
  const estimate = await (await staff.request.get(`/api/v1/staff/visits/${visitId}/bill`)).json()
  const issued = await call(staff, 'POST', `/api/v1/staff/visits/${visitId}/bill`, { expected_total_paise: estimate.preview.total_paise })
  expect(issued.status(), 'bill issued').toBe(201)
  return (await issued.json()).bill
}

// Pay what is due on a bill in cash; the table closes with it.
export async function payByApi(staff: Page, bill: { id: string; due_paise: number }) {
  const paid = await call(staff, 'POST', `/api/v1/staff/bills/${bill.id}/payments`, { tenders: [{ method: 'CASH', amount_paise: bill.due_paise }] }, { 'Idempotency-Key': randomUUID() })
  expect(paid.status(), 'payment').toBe(201)
}

// Follow the same portal switch and sidebar or phone controls as a signed-in user.
export async function openView(page: Page, label: string) {
  const nav = page.locator('.staff-sidebar nav button:visible, .staff-mobile-nav button:visible')
  await nav.first().waitFor()
  const target = nav.filter({ hasText: new RegExp(`^${label}`) }).first()
  if (!await target.count()) {
    const admin = ['Reports', 'Team', 'Menu', 'Settings'].includes(label)
    await page.getByRole('button', { name: admin ? 'Administration' : 'Operations', exact: true }).click()
    await target.waitFor()
  }
  if (await target.getAttribute('aria-current') !== 'page') await target.click()
}

// Kitchen tickets, before and after the kitchen display of Task 14 replaced the old cards.
export const tickets = (page: Page) => page.locator('[data-testid="ticket"], .kitchen-card')

// Primary actions must be comfortable to hit with a thumb: at least 44 by 44 CSS pixels.
export async function expectTapTarget(control: Locator, min = 44) {
  await expect(control).toBeVisible()
  const box = (await control.boundingBox())!
  expect(Math.min(box.width, box.height), `tap target of ${await control.evaluate(node => node.outerHTML.slice(0, 80))}`).toBeGreaterThanOrEqual(min)
}

// A second background on the touch target used to show around the switch track.
export async function expectSwitchPosition(control: Locator, checked: boolean) {
  await expect(control).toHaveAttribute('aria-checked', String(checked))
  await expect.poll(() => control.evaluate(button => {
    const target = button.getBoundingClientRect()
    const thumb = button.querySelector('span')!.getBoundingClientRect()
    const track = getComputedStyle(button, '::before')
    return {
      background: getComputedStyle(button).backgroundColor,
      width: target.width, height: target.height,
      trackHeight: track.height,
      top: Math.round(thumb.top - target.top - parseFloat(track.top)),
      bottom: Math.round(target.bottom - thumb.bottom - parseFloat(track.bottom)),
      left: Math.round(thumb.left - target.left),
      right: Math.round(target.right - thumb.right),
    }
  })).toEqual({
    background: 'rgba(0, 0, 0, 0)', width: 52, height: 44, trackHeight: '30px',
    top: 3, bottom: 3, left: checked ? 25 : 3, right: checked ? 3 : 25,
  })
}

export async function expectNoSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
}

// Every visible control that `selector` matches inside `scope` is thumb-sized. Fails when nothing
// matches, so a renamed class cannot turn the check into a no-op. Returns how many it measured.
export async function expectTapTargets(scope: Page | Locator, selector: string, min = 44) {
  const boxes = await scope.locator(selector).evaluateAll(nodes => nodes.map(node => {
    const box = node.getBoundingClientRect()
    return { what: node.outerHTML.slice(0, 90), width: box.width, height: box.height }
  }).filter(box => box.width > 0 && box.height > 0))
  expect(boxes.length, `visible controls matching ${selector}`).toBeGreaterThan(0)
  const small = boxes.filter(box => Math.min(box.width, box.height) < min - 0.5).map(box => `${Math.round(box.width)}x${Math.round(box.height)} ${box.what}`)
  expect(small, `controls smaller than ${min} px`).toEqual([])
  return boxes.length
}

// The words of `locator` are all on screen: not cut with an ellipsis, not clipped by its box.
export async function expectFullText(locator: Locator) {
  const hidden = await locator.evaluate(node => {
    const range = document.createRange()
    range.selectNodeContents(node)
    return range.getBoundingClientRect().width - node.getBoundingClientRect().width
  })
  expect(hidden, `pixels of "${await locator.textContent()}" that do not fit`).toBeLessThanOrEqual(0.5)
}

// A guest's order through the menu itself: dish, "Add", basket, "Place order". Returns the order.
export async function orderOnScreen(guest: Page, dish: string, expectStatus = 201) {
  await guest.locator('.dish-card', { hasText: dish }).locator('.dish-name').click()
  await guest.getByRole('button', { name: 'Increase quantity' }).click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.header-cart').click()
  const placed = guest.waitForResponse(response => new URL(response.url()).pathname === '/api/v1/orders' && response.request().method() === 'POST')
  await guest.locator('.cart-sheet .checkout-button').click()
  const response = await placed
  expect(response.status(), 'order placed on screen').toBe(expectStatus)
  return response.json()
}

// How long `happened` took, in milliseconds, written into the report: the suite's record of how
// fast a pushed change really reaches another screen.
export async function timed(label: string, happened: () => Promise<unknown>) {
  const started = Date.now()
  await happened()
  const took = Date.now() - started
  test.info().annotations.push({ type: 'delay', description: `${label}: ${took} ms` })
  console.log(`      delay  ${label}: ${took} ms`)
  return took
}

export async function pick(field: Locator, choice: string | { label: string }) {
  await field.click()
  const sheet = field.page().locator('dialog.db-picker-sheet[open]')
  const option = typeof choice === 'string'
    ? sheet.locator(`[role="option"][data-value="${choice}"]`)
    : sheet.getByRole('option', { name: choice.label, exact: true })
  await option.click()
  await expect(sheet).toHaveCount(0)
}
