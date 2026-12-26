import { expect, test } from '@playwright/test'
import { pick, allowOn, billByApi, call, closeAll, enableBilling, expectNoProblems, expectNoSidewaysScroll, guestPage, openView, orderByApi, payByApi, seedTenant, serveEverything, staffPage } from '../support/world'

test.skip(process.env.E2E_REPORTS !== '1', 'Requires an API started with REPORTS_ENABLED=1.')
test.afterEach(() => expectNoProblems())
test.afterAll(closeAll)

test('a manager sees sales and payments from a posted bill and can export them', async ({ browser }) => {
  const tenant = seedTenant()
  const manager = await staffPage(browser, tenant, 'manager', { width: 320, height: 740 })
  const owner = await staffPage(browser, tenant, 'owner')
  await enableBilling(owner, tenant)
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { dish: 'Paneer Tikka', quantity: 1 })
  await serveEverything(manager, order)
  const bill = await billByApi(manager, order.visit_id)
  await guest.close()
  await payByApi(manager, bill)

  await openView(manager, 'Reports')
  const reports = manager.getByRole('combobox', { name: 'Report', exact: true })
  await expect(reports).toBeVisible()
  await expect(manager.getByRole('region', { name: 'Daily activity' })).toContainText('₹320.00')
  await expect(manager.locator('.reports-totals > div').filter({ hasText: 'Average bill before tax' })).toContainText('₹320.00')
  await expect(manager.locator('.period-bars .report-bar-fill')).toHaveCount(2)
  await manager.screenshot({ path: test.info().outputPath('overview-mobile.png'), fullPage: true })
  await expect(manager.getByRole('region', { name: 'Sales by category' })).toContainText('₹320.00')
  await expect(manager.getByRole('region', { name: 'How guests paid' })).toContainText('₹336.00')
  await manager.getByRole('radio', { name: 'Last 7 days' }).click()
  await expect(manager.getByRole('radio', { name: 'Last 7 days' })).toHaveAttribute('aria-checked', 'true')
  await expectNoSidewaysScroll(manager)
  await manager.getByRole('radio', { name: 'Today', exact: true }).click()
  await expect(manager.getByRole('radio', { name: 'Today', exact: true })).toHaveAttribute('aria-checked', 'true')
  await pick(reports, { label: 'Sales' })
  await expect(manager.getByRole('region', { name: 'Sales breakdown' })).toContainText('₹336.00')
  await pick(reports, { label: 'Payments' })
  await expect(manager.getByRole('region', { name: 'Payments breakdown' })).toContainText('₹336.00')
  await expect(manager.getByRole('region', { name: 'Gross receipts by payment method' })).toContainText('100.0%')
  await expect(manager.getByRole('img', { name: /^Gross receipts by payment method/ })).toHaveAttribute('aria-label', /₹336.00/)
  const downloadable = manager.waitForEvent('download')
  await manager.getByRole('link', { name: 'Download CSV' }).click()
  expect((await downloadable).suggestedFilename()).toMatch(/^payments_.*\.csv$/)

  await pick(reports, { label: 'Tax' })
  const taxes = manager.getByRole('region', { name: 'Tax breakdown' })
  await expect(taxes).toContainText('₹320.00')
  await expect(taxes).toContainText('5%')
  await expect(manager.getByRole('region', { name: 'Document numbers' })).toContainText(bill.invoice_number)
  const taxDownload = manager.waitForEvent('download')
  await manager.getByRole('link', { name: 'Download CSV' }).click()
  expect((await taxDownload).suggestedFilename()).toMatch(/^tax_.*\.csv$/)

  await pick(reports, { label: 'Items' })
  await expect(manager.getByRole('region', { name: 'Item breakdown' })).toContainText('Paneer Tikka')
  await manager.getByLabel('Find an item').fill('no matching dish')
  await expect(manager.locator('.report-charts')).toHaveCount(0)
  await expect(manager.getByText('No items match your search.')).toBeVisible()
  await manager.getByLabel('Find an item').fill('')
  await pick(reports, { label: 'Rush hours' })
  await expect(manager.getByRole('region', { name: 'Rush hours' })).toBeVisible()
  await expect(manager.getByText('Busiest hour', { exact: true })).toBeVisible()
  await expect(manager.getByLabel('Report scope')).toHaveCount(0)

  await pick(reports, { label: 'Kitchen and service' })
  await expect(manager.getByRole('region', { name: 'Service timings', exact: true })).toContainText('Order to table')
  await pick(reports, { label: 'Tables' })
  const tables = manager.getByRole('region', { name: 'Table performance' })
  await expect(tables.getByRole('row', { name: /^T1/ })).toContainText('₹320.00')
  await pick(reports, { label: 'Staff' })
  const staff = manager.getByRole('region', { name: 'Staff activity' })
  await expect(staff).toContainText(tenant.staff.manager.full_name)
  await pick(reports, { label: 'Guests' })
  await expect(manager.getByRole('region', { name: 'Orders per visit' })).toContainText('1 order')
  await expect(manager.getByRole('region', { name: 'Guest visits by day' }).locator('tfoot')).toContainText('₹320.00')
  await expectNoSidewaysScroll(manager)

  const otherGuest = await guestPage(browser, tenant, 'T2')
  const cancelledOrder = await orderByApi(otherGuest, tenant, { dish: 'Paneer Tikka', quantity: 1 })
  await serveEverything(manager, cancelledOrder)
  const cancelledBill = await billByApi(manager, cancelledOrder.visit_id)
  const reason = 'Duplicate printed bill'
  expect((await call(manager, 'POST', `/api/v1/staff/bills/${cancelledBill.id}/void`, { reason })).status()).toBe(200)
  await otherGuest.close()
  await pick(reports, { label: 'Discounts and cancellations' })
  const details = manager.getByRole('region', { name: 'Adjustment and cancellation details' })
  await expect(details.getByRole('row', { name: new RegExp(cancelledBill.invoice_number) })).toContainText(reason)
  const detailsDownload = manager.waitForEvent('download')
  await manager.getByRole('link', { name: 'Download CSV' }).click()
  expect((await detailsDownload).suggestedFilename()).toMatch(/^adjustments_.*\.csv$/)

  await openView(owner, 'Reports')
  await expect(owner.getByRole('region', { name: 'Daily activity' })).toBeVisible()
  await owner.screenshot({ path: test.info().outputPath('overview-desktop.png'), fullPage: true, mask: [owner.locator('.staff-sidebar-bottom')] })
  await pick(owner.getByLabel('Report scope'), 'all')
  await owner.getByRole('button', { name: 'Apply filters', exact: true }).click()
  await expect(owner.getByRole('region', { name: 'All outlets overview' })).toContainText('₹336.00')
  await expect(owner.getByRole('region', { name: 'Sales by outlet' })).toContainText('₹320.00')
  await owner.getByRole('navigation', { name: 'Report submodules' }).getByRole('link', { name: 'Sales', exact: true }).click()
  await expect(owner.getByRole('region', { name: 'Report by outlet' })).toContainText('₹336.00')
  await expect(owner.getByRole('region', { name: 'Sales breakdown' })).toContainText('₹336.00')
  await owner.getByRole('navigation', { name: 'Report submodules' }).getByRole('link', { name: 'Tax', exact: true }).click()
  const series = owner.getByRole('region', { name: 'Document numbers' })
  await expect(series).toContainText(bill.invoice_number)
  await expect(series.getByRole('columnheader', { name: 'Outlet' })).toBeVisible()
})


test('report filters survive navigation and reload without stale results or overwritten drafts', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  await openView(owner, 'Reports')
  const panel = owner.locator('.reports-panel')
  const modules = owner.getByRole('navigation', { name: 'Report submodules' })
  const reportsToggle = owner.getByRole('button', { name: 'Reports', exact: true })
  await expect(reportsToggle).toHaveAttribute('aria-expanded', 'true')
  await expect(modules.getByRole('link')).toHaveCount(11)
  await expect(modules).toHaveCSS('overflow-y', 'visible')
  await reportsToggle.click()
  await expect(modules).toHaveCount(0)
  await expect(reportsToggle).toHaveAttribute('aria-expanded', 'false')
  await reportsToggle.click()
  await expect(modules.getByRole('link')).toHaveCount(11)
  const from = panel.getByLabel('From', { exact: true })
  const to = panel.getByLabel('To', { exact: true })
  await expect(from).not.toHaveValue('')
  const today = await from.inputValue()
  const originalExport = await panel.getByRole('link', { name: 'Download CSV' }).getAttribute('href')
  await from.fill('2000-01-01')
  await to.fill('2000-01-01')
  await expect(panel.getByText('Filter changes are pending.', { exact: false })).toBeVisible()
  await expect(panel.getByRole('link', { name: 'Download CSV' })).toHaveAttribute('href', originalExport!)

  // A visibility refresh must never overwrite a date edit that has not been applied.
  const refreshed = owner.waitForResponse(response => response.url().includes('/reports/overview?'))
  await owner.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await refreshed
  await expect(from).toHaveValue('2000-01-01')

  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let arrived!: () => void
  const started = new Promise<void>(resolve => { arrived = resolve })
  await owner.route('**/reports/overview?**from=2000-01-01**', async route => {
    const response = await route.fetch()
    arrived()
    await gate
    await route.fulfill({ response })
  }, { times: 1 })
  await panel.getByRole('button', { name: 'Apply filters', exact: true }).click()
  await started
  await expect(panel.getByRole('link', { name: 'Download CSV' })).toHaveCount(0)
  await modules.getByRole('link', { name: 'Sales', exact: true }).click()
  await expect(panel.getByRole('heading', { name: 'Sales', exact: true })).toBeVisible()
  await expect(panel.getByText('No bills in this period.')).toBeVisible()
  release()
  await expect(panel.getByRole('region', { name: 'Daily activity' })).toHaveCount(0)
  await expect(owner).toHaveURL(/reports\/sales\?from=2000-01-01&to=2000-01-01$/)
  await owner.reload()
  await expect(panel.getByRole('heading', { name: 'Sales', exact: true })).toBeVisible()
  await expect(from).toHaveValue('2000-01-01')
  await owner.goBack()
  await expect(panel.getByRole('heading', { name: 'Overview', exact: true })).toBeVisible()
  await expect(from).toHaveValue('2000-01-01')
  await panel.getByRole('radio', { name: 'Today', exact: true }).click()
  await expect(from).toHaveValue(today)
  await expect(panel.getByText('Filter changes are pending.', { exact: false })).toHaveCount(0)
  // Reset also discards draft edits when the URL is already on the default day.
  await from.fill('2000-01-01')
  await panel.getByRole('radio', { name: 'Today', exact: true }).click()
  await expect(from).toHaveValue(today)

  // An untouched default range follows the server's business-day rollover.
  await owner.route('**/reports/overview?grain=day', async route => {
    const response = await route.fetch()
    const result = await response.json()
    await route.fulfill({ response, json: { ...result, from: '2027-01-01', to: '2027-01-01', today: '2027-01-01' } })
  }, { times: 1 })
  const rolled = owner.waitForResponse(response => response.url().includes('/reports/overview?'))
  await owner.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await rolled
  await expect(from).toHaveValue('2027-01-01')
  await expect(panel.getByText('Filter changes are pending.', { exact: false })).toHaveCount(0)

  await pick(panel.getByLabel('Report scope'), 'all')
  await panel.getByRole('button', { name: 'Apply filters', exact: true }).click()
  await expect(panel.getByRole('region', { name: 'All outlets overview' })).toBeVisible()
  await modules.getByRole('link', { name: 'Tables', exact: true }).click()
  await expect(panel.getByLabel('Report scope')).toHaveAttribute('data-value', 'outlet')
  await expect(owner).toHaveURL(/\/admin\/reports\/tables\?from=2027-01-01&to=2027-01-01$/)
  await expect(panel.getByRole('link', { name: 'Download CSV' })).toBeVisible()
  await expectNoSidewaysScroll(owner)

  // A failed refresh clears both charts and the export instead of presenting an old snapshot.
  allowOn(owner, /503 GET .*\/reports\/tables/)
  await owner.route('**/reports/tables?**', route => route.fulfill({ status: 503, json: { detail: 'Report temporarily unavailable' } }), { times: 1 })
  await panel.getByRole('button', { name: 'Refresh report' }).click()
  await expect(panel.getByRole('alert')).toBeVisible()
  await expect(panel.locator('.report-charts')).toHaveCount(0)
  await expect(panel.getByRole('link', { name: 'Download CSV' })).toHaveCount(0)
  await panel.getByRole('button', { name: 'Refresh report' }).click()
  await expect(panel.getByRole('link', { name: 'Download CSV' })).toBeVisible()
  await expect(panel.getByRole('alert')).toHaveCount(0)
})

test('charts distinguish gross receipts, refunds, tips, negative sales and missing timing samples', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  await owner.route('**/reports/payments?**', async route => {
    const response = await route.fetch()
    const report = await response.json()
    await route.fulfill({ response, json: { ...report,
      totals: { collected_paise: 50000, tips_paise: 2000 },
      rows: [
        { method: 'CASH', kind: 'PAYMENT', entries: 1, amount_paise: 60000 },
        { method: 'UPI', kind: 'PAYMENT', entries: 1, amount_paise: 40000 },
        { method: 'CASH', kind: 'REFUND', entries: 1, amount_paise: -30000 },
        { method: 'UPI', kind: 'REVERSAL', entries: 1, amount_paise: -20000 },
        { method: 'CASH', kind: 'TIP', entries: 1, amount_paise: 2000 },
      ],
    } })
  })
  await owner.goto('/staff/reports/payments')
  const panel = owner.locator('.reports-panel')
  await expect(panel.getByRole('img', { name: /^Gross receipts by payment method/ })).toHaveAttribute('aria-label', /Total ₹1,000.00/)
  await expect(panel.getByRole('region', { name: 'Gross receipts by payment method' })).toContainText('60.0%')
  await expect(panel.getByRole('region', { name: 'Refunds and reversals by method' })).toContainText('₹300.00')
  await expect(panel.locator('.reports-totals')).toContainText('₹500.00')
  await expect(panel.locator('.reports-totals')).toContainText('₹20.00')

  await owner.route('**/reports/sales?**', async route => {
    const response = await route.fetch()
    const report = await response.json()
    await route.fulfill({ response, json: { ...report, rows: [
      { period: '2026-12-10', net_sales_paise: 10000, collected_paise: 12000 },
      { period: '2026-12-11', net_sales_paise: -5000, collected_paise: 0 },
    ] } })
  })
  await owner.getByRole('navigation', { name: 'Report submodules' }).getByRole('link', { name: 'Sales', exact: true }).click()
  const trend = panel.getByRole('region', { name: 'Sales and collections over time' })
  await expect(trend.locator('.report-trend-selection')).toContainText('11 Dec 2026')
  await expect(trend.locator('.report-trend-selection')).toContainText('-₹50.00')
  await trend.getByRole('slider', { name: 'Select period' }).fill('0')
  await expect(trend.locator('.report-trend-selection')).toContainText('10 Dec 2026')
  await expect(trend.locator('.report-trend-selection')).toContainText('₹120.00')
  await trend.getByRole('button', { name: 'Bars' }).click()
  const bars = trend.locator('svg rect:not(.chart-hit)')
  await expect(bars).toHaveCount(4)
  expect(await bars.nth(0).getAttribute('x')).not.toBe(await bars.nth(2).getAttribute('x'))
  await trend.getByRole('button', { name: 'Data' }).click()
  await expect(trend.getByRole('row').filter({ hasText: '11 Dec 2026' })).toContainText('-₹50.00')
  await trend.getByRole('button', { name: 'Trend' }).click()
  await expect(trend.getByRole('slider')).toHaveValue('0')
  await expect(trend.locator('svg')).not.toHaveAttribute('viewBox', /NaN|Infinity/)

  await owner.route('**/reports/service?**', async route => {
    const response = await route.fetch()
    const report = await response.json()
    await route.fulfill({ response, json: { ...report, rows: [
      { kind: 'ORDER_TO_TABLE', day: null, average_seconds: null, samples: 0 },
    ] } })
  })
  await owner.getByRole('navigation', { name: 'Report submodules' }).getByRole('link', { name: 'Kitchen and service', exact: true }).click()
  await expect(panel.getByRole('region', { name: 'Average service timings', exact: true })).toContainText('No non-zero values')
})

test('item filters map the chosen measure, category, totals and displayed CSV to the same rows', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  await owner.route('**/reports/items?**', async route => {
    const response = await route.fetch()
    const result = await response.json()
    const empty = { billed_units: 0, complimentary_units: 0, net_paise: 0, credited_units: 0, credited_net_paise: 0, cancelled_units: 0 }
    await route.fulfill({ response, json: { ...result, rows: [
      { ...empty, offering_id: 'dish', item_name: 'Paneer Tikka', variant_name: 'Regular', category: 'Main Course', served_units: 12 },
      { ...empty, offering_id: 'drink', item_name: 'Masala Tea', variant_name: 'Regular', category: 'Drinks', served_units: 3 },
    ], totals: { ...empty, served_units: 15 } } })
  })
  await owner.goto('/staff/reports/items')
  await expect(owner).toHaveURL(/\/admin\/reports\/items(?:\?|$)/)
  const panel = owner.locator('.reports-panel')
  await expect(panel.getByRole('combobox', { name: 'Measure', exact: true })).toHaveAttribute('data-value', 'served_units')
  await expect(panel.getByRole('region', { name: 'Most served dishes', exact: true })).toContainText('12')
  await pick(panel.getByRole('combobox', { name: 'Category', exact: true }), 'Drinks')
  const table = panel.getByRole('region', { name: 'Item breakdown' })
  await expect(table).toContainText('Masala Tea')
  await expect(table).not.toContainText('Paneer Tikka')
  await expect(table.locator('tfoot')).toContainText('Filtered total')
  await expect(table.locator('tfoot td').nth(6)).toHaveText('3')
  await expect(panel.getByRole('region', { name: 'Most served dishes', exact: true })).not.toContainText('Paneer Tikka')
  const downloading = owner.waitForEvent('download')
  await panel.getByRole('button', { name: 'Export displayed items' }).click()
  const stream = await (await downloading).createReadStream()
  let csv = ''
  for await (const part of stream!) csv += part.toString()
  expect(csv).toContain('Masala Tea')
  expect(csv).toContain('Filtered total')
  expect(csv).not.toContain('Paneer Tikka')

  await pick(panel.getByRole('combobox', { name: 'Measure', exact: true }), 'net_paise')
  await expect(panel.getByRole('region', { name: 'Dishes by net menu value', exact: true })).toContainText('No non-zero values')
  await expect(table.getByRole('columnheader', { name: 'Net value', exact: true })).toHaveAttribute('aria-sort', 'descending')
  await panel.getByLabel('Find an item').fill('not a dish')
  await expect(panel.locator('.report-charts')).toHaveCount(0)
  await expect(panel.getByRole('button', { name: 'Export displayed items' })).toBeDisabled()
  await panel.getByRole('button', { name: 'Clear item filters' }).click()
  await expect(table).toContainText('Paneer Tikka')
  await expect(table).toContainText('Masala Tea')
  await owner.setViewportSize({ width: 320, height: 740 })
  const filterToggle = panel.getByRole('button', { name: /^Filters/ })
  await expect(filterToggle).toHaveAttribute('aria-expanded', 'false')
  await expect(panel.getByRole('form', { name: 'Report filters' })).toBeHidden()
  await filterToggle.click()
  await expect(panel.getByRole('form', { name: 'Report filters' })).toBeVisible()
  await expectNoSidewaysScroll(owner)
})


test('report buttons and filters stay inside padded containers at breakpoint edges', async ({ browser }) => {
  const tenant = seedTenant()
  const owner = await staffPage(browser, tenant, 'owner')
  await owner.route('**/reports/items?**', async route => {
    const response = await route.fetch()
    const result = await response.json()
    await route.fulfill({ response, json: { ...result, rows: [{
      offering_id: 'layout-dish', item_name: 'A dish with a long descriptive name', variant_name: 'Large portion',
      category: 'Main courses and seasonal specials', billed_units: 0, complimentary_units: 0,
      net_paise: 0, credited_units: 0, credited_net_paise: 0, served_units: 12, cancelled_units: 0,
    }] } })
  })
  for (const module of ['items', 'sales']) {
    await owner.goto(`/staff/reports/${module}`)
    await expect(owner.locator('.report-applied-range')).toBeVisible()
    for (const width of [320, 360, 390, 600, 601, 620, 640, 768, 820, 821, 1024, 1100, 1101, 1280, 1440]) {
      await owner.setViewportSize({ width, height: 900 })
      const toggle = owner.locator('.report-filter-toggle')
      if (await toggle.isVisible() && await toggle.getAttribute('aria-expanded') === 'false') await toggle.click()
      await expectNoSidewaysScroll(owner)
      const violations = await owner.locator('.reports-panel').evaluate(panel => {
        const issues: string[] = []
        const controls = [...panel.querySelectorAll<HTMLElement>('button,input,select,a')].filter(element => element.getClientRects().length)
        for (const element of controls) {
          const parent = element.closest('.reports-filters,.reports-item-toolbar,.report-module-head,.report-module-picker,.report-chart') || panel
          const box = element.getBoundingClientRect(), container = parent.getBoundingClientRect(), style = getComputedStyle(parent)
          const left = container.left + parseFloat(style.paddingLeft) + parseFloat(style.borderLeftWidth || '0')
          const right = container.right - parseFloat(style.paddingRight) - parseFloat(style.borderRightWidth || '0')
          const top = container.top + parseFloat(style.paddingTop) + parseFloat(style.borderTopWidth || '0')
          const bottom = container.bottom - parseFloat(style.paddingBottom) - parseFloat(style.borderBottomWidth || '0')
          const label = element.closest('label')?.getBoundingClientRect()
          const name = element.getAttribute('type') || element.textContent?.trim().slice(0, 50) || element.tagName
          if (box.left < left - 1 || box.right > right + 1 || box.top < top - 1 || box.bottom > bottom + 1) issues.push(`${name} escapes ${parent.className}`)
          if (label && (box.left < label.left - 1 || box.right > label.right + 1)) issues.push(`${name} escapes its label`)
        }
        for (let first = 0; first < controls.length; first++) {
          const a = controls[first].getBoundingClientRect()
          for (let second = first + 1; second < controls.length; second++) {
            const b = controls[second].getBoundingClientRect()
            if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1) issues.push('Report controls overlap')
          }
        }
        return issues
      })
      expect(violations, `${module} at ${width}px`).toEqual([])
    }
  }
})
