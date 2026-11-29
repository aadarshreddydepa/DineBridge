import { execSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { expect, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test'

// What `manage.py seed_e2e_tenant` prints: a fresh restaurant for one spec file.
export type Tenant = {
  tenant_slug: string; outlet_id: string; password: string
  staff: Record<'owner' | 'manager' | 'waiter' | 'waiter2' | 'kitchen' | 'cashier' | 'former', { email: string; full_name: string; id: string }>
  tables: { label: string; id: string; qr_path: string }[]
  dishes: string[]
}
export type Role = keyof Tenant['staff']

export const PHONE = { width: 390, height: 844 }
export const DESKTOP = { width: 1280, height: 800 }
const REPO = path.resolve(__dirname, '../../..')
const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'

// Every context is made here, so each one has the base URL whatever the runner's defaults are.
export function newContext(browser: Browser, viewport = DESKTOP): Promise<BrowserContext> {
  const phone = viewport.width < 600
  return browser.newContext({ baseURL: BASE_URL, viewport, isMobile: phone, hasTouch: phone })
}

// Each spec file seeds its own restaurant in beforeAll, so no spec depends on another's leftovers
// and no account meets an earlier run's login limit.
export function seedTenant(): Tenant {
  const command = process.env.E2E_SEED_COMMAND || 'docker compose run --rm -T ops python manage.py seed_e2e_tenant'
  const output = execSync(command, { cwd: REPO, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] })
  return JSON.parse(output.slice(output.indexOf('{'))) as Tenant
}

export const tableOf = (tenant: Tenant, label: string) => tenant.tables.find(table => table.label === label)!

// Page errors and server errors seen by any page of the running test. Each spec asserts in
// afterEach that there were none: a refused request (401, 403, 409, 429) is not a problem, a 500 is.
export const problems: string[] = []
function watch(page: Page) {
  page.on('pageerror', error => problems.push(`pageerror: ${error.message}`))
  page.on('response', response => { if (response.status() >= 500) problems.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname.replace(/\/q\/.+/, '/q/<token>')}`) })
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

// A signed-in staff browser on the portal. Signs in through the API: one login per call, and the
// API allows 20 a minute per address, so call it once per person per spec file and keep the page.
export async function staffPage(browser: Browser, tenant: Tenant, role: Role, viewport = DESKTOP): Promise<Page> {
  const context = await newContext(browser, viewport)
  await context.addInitScript(countBeeps)
  const page = await context.newPage()
  watch(page)
  const login = await page.request.post('/api/v1/staff/login', {
    data: { email: tenant.staff[role].email, password: tenant.password }, headers: { 'X-CSRFToken': await csrf(page) },
  })
  expect(login.status(), `sign-in of ${role}`).toBe(200)
  await page.goto('/staff')
  return page
}

// A guest's phone that has scanned the table's QR code and sees the menu.
export async function guestPage(browser: Browser, tenant: Tenant, label: string): Promise<Page> {
  const context = await newContext(browser, PHONE)
  await context.addInitScript(outlet => sessionStorage.setItem(`dinebridge:intro:${outlet}`, '1'), tenant.outlet_id)  // no welcome animation
  const page = await context.newPage()
  watch(page)
  await page.goto(tableOf(tenant, label).qr_path)  // /q/<token> answers 302 to /menu?outlet=...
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

// Open a staff view from whichever navigation is on screen: the sidebar, or the phone's bottom bar
// (and its "More" menu when the view is in there).
export async function openView(page: Page, label: string) {
  const inNav = page.locator('.staff-sidebar nav button:visible, .staff-mobile-nav button:visible').filter({ hasText: new RegExp(`^${label}`) })
  if (!await inNav.count()) await page.getByTestId('bar-more').click()
  await page.locator('.staff-sidebar nav button:visible, .staff-mobile-nav button:visible, .staff-more button:visible').filter({ hasText: new RegExp(`^${label}`) }).first().click()
}

// Kitchen tickets, before and after the kitchen display of Task 14 replaced the old cards.
export const tickets = (page: Page) => page.locator('[data-testid="ticket"], .kitchen-card')

// Primary actions must be comfortable to hit with a thumb: at least 44 by 44 CSS pixels.
export async function expectTapTarget(control: Locator, min = 44) {
  await expect(control).toBeVisible()
  const box = (await control.boundingBox())!
  expect(Math.min(box.width, box.height), `tap target of ${await control.evaluate(node => node.outerHTML.slice(0, 80))}`).toBeGreaterThanOrEqual(min)
}

export async function expectNoSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
}
