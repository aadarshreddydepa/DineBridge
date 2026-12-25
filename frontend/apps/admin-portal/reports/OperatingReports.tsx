import Picker from '@dinebridge/ui/Picker'
import { useState } from 'react'
import { ChartNoAxesCombined } from 'lucide-react'
import { rupees } from '@dinebridge/ui/money'
import { dateLabel, hourLabel, number, show, WEEKDAYS, type ReportRow as Row } from './format'
import MenuMap from './MenuMap'
import ReportCharts, { dishName } from './ReportCharts'
import { ITEM_METRICS, type ItemMetric } from './itemMetrics'


const ITEM_COLUMNS = [
  ['billed_units', 'Billed'], ['complimentary_units', 'Complimentary'], ['net_paise', 'Net value'],
  ['credited_units', 'Credited'], ['credited_net_paise', 'Credited value'],
  ['served_units', 'Served'], ['cancelled_units', 'Cancelled'],
]

export function ItemsReport({ rows }: { rows: Row[] }) {
  const [selectedMetric, setMetric] = useState<ItemMetric | null>(null)
  const metric = selectedMetric || (rows.some(row => Number(row.billed_units) > 0) ? 'billed_units'
    : rows.some(row => Number(row.served_units) > 0) ? 'served_units' : rows.some(row => Number(row.cancelled_units) > 0) ? 'cancelled_units' : 'billed_units')
  const [filter, setFilter] = useState('')
  const [category, setCategory] = useState('')
  const categories = [...new Set(rows.map(row => String(row.category)))].sort()
  const visible = rows.filter(row => (!category || row.category === category) &&
    [row.item_name, row.variant_name, row.category].some(value => String(value ?? '').toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase())))
    .sort((one, two) => Number(two[metric]) - Number(one[metric]) || String(one.item_name).localeCompare(String(two.item_name)))
  const filtered = !!filter.trim() || !!category
  const totals = Object.fromEntries(ITEM_COLUMNS.map(([field]) => [field, visible.reduce((sum, row) => sum + Number(row[field] || 0), 0)]))

  function downloadShown() {
    const cell = (value: unknown) => {
      const text = String(value ?? '')
      const safe = typeof value === 'string' && /^[=+@\-\t\r]/.test(text) ? "'" + text : text
      return '"' + safe.replaceAll('"', '""') + '"'
    }
    const fields = ['item_name', 'variant_name', 'category', ...ITEM_COLUMNS.map(([field]) => field)]
    const csv = [fields, ...visible.map(row => fields.map(field => row[field])), [filtered ? 'Filtered total' : 'Total', '', '', ...ITEM_COLUMNS.map(([field]) => totals[field])]]
      .map(row => row.map(cell).join(',')).join('\r\n')
    const url = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url; link.download = 'items_displayed.csv'; link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  if (!rows.length) return <p className="report-empty-state" role="status">No item activity for these dates. Choose a different date range to see your dishes.</p>
  return <>
    <div className="reports-item-toolbar">
      <div className="reports-item-controls staff-form" role="group" aria-label="Item filters">
        <label>Find an item<input type="search" placeholder="Dish, portion or category" value={filter} onChange={event => setFilter(event.target.value)} /></label>
        <label>Category<Picker value={category} onChange={event => setCategory(event.target.value)}>
          <option value="">All categories</option>{category && !categories.includes(category) && <option value={category}>{category} (no activity)</option>}{categories.map(value => <option key={value}>{value}</option>)}
        </Picker></label>
        <label>Measure<Picker value={metric} onChange={event => setMetric(event.target.value as ItemMetric)}>
          {Object.entries(ITEM_METRICS).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
        </Picker></label>
      </div>
      <div className="report-item-status"><p role="status">{visible.length} of {rows.length} items, ranked by {ITEM_METRICS[metric].label.toLowerCase()}</p>
        <div>{filtered && <button type="button" className="staff-secondary" onClick={() => { setFilter(''); setCategory('') }}>Clear item filters</button>}
          <button type="button" className="staff-secondary" disabled={!visible.length} onClick={downloadShown}>Export displayed items</button></div>
      </div>
    </div>
    {visible.length === 0 ? <p className="report-empty-state" role="status">No items match your search. Clear the search or choose another category.</p> : <>
    <ReportCharts name="items" rows={visible} itemMetric={metric} />
    <MenuMap rows={visible} />
    <div className="reports-table" tabIndex={0} role="region" aria-label="Item breakdown">
      <table>
        <thead><tr><th scope="col">Item and portion</th><th scope="col">Category</th>{ITEM_COLUMNS.map(([key, label]) =>
          <th key={key} scope="col" aria-sort={key === metric ? 'descending' : undefined}>{label}</th>)}</tr></thead>
        <tbody>{visible.map(row => <tr key={row.offering_id}>
          <th scope="row">{dishName(row)}</th><td>{row.category}</td>
          {ITEM_COLUMNS.map(([key]) => <td key={key}>{show(key, Number(row[key]))}</td>)}
        </tr>)}</tbody>
        <tfoot><tr><th scope="row">{filtered ? 'Filtered total' : 'Total'}</th><td />{ITEM_COLUMNS.map(([key]) => <td key={key}>{show(key, totals[key])}</td>)}</tr></tfoot>
      </table>
    </div></>}
  </>
}

const average = (row: Row) => Number(row.orders) / Number(row.business_days)

export function HoursReport({ rows, totals }: { rows: Row[]; totals: Record<string, number> }) {
  const active = rows.filter(row => Number(row.orders) > 0).map(row => Number(row.hour))
  const first = Math.min(...active)
  const hours = active.length ? Array.from({ length: Math.max(...active) - first + 1 }, (_, index) => first + index) : []
  const bySlot = new Map(rows.map(row => [`${row.weekday}:${row.hour}`, row]))
  const peak = rows.reduce<Row | undefined>((busiest, row) => !busiest || average(row) > average(busiest) ? row : busiest, undefined)
  const busiest = peak ? average(peak) : 0

  return <>
    <div className="reports-totals">
      <div><span>Orders</span><strong>{totals.orders.toLocaleString('en-IN')}</strong></div>
      <div><span>Busiest hour</span><strong>{peak && busiest > 0 ? `${WEEKDAYS[Number(peak.weekday) - 1].slice(0, 3)} ${hourLabel(Number(peak.hour))}` : '—'}</strong></div>
      <div><span>Units ordered</span><strong>{totals.ordered_units.toLocaleString('en-IN')}</strong></div>
    </div>
    {totals.orders > 0 ? <>
      <h3>Orders by day and hour</h3>
      <p className="staff-muted">Average orders in each hour, from the first to the last busy one. Darker means busier.</p>
      <div className="reports-table reports-hours" tabIndex={0} role="region" aria-label="Rush hours">
        <table>
          <thead><tr><th scope="col">Business day</th>{hours.map(hour => <th key={hour} scope="col">{hourLabel(hour)}</th>)}</tr></thead>
          <tbody>{WEEKDAYS.map((day, index) => rows.some(row => row.weekday === index + 1) && <tr key={day}>
            <th scope="row">{day}</th>
            {hours.map(hour => {
              const row = bySlot.get(`${index + 1}:${hour}`)
              const count = row ? average(row) : 0
              return <td key={hour} data-intensity={count ? Math.ceil(4 * count / busiest) : 0}>{count ? number(count) : ''}</td>
            })}
          </tr>)}</tbody>
        </table>
      </div>
    </> : <p className="staff-muted">No orders in this period.</p>}
  </>
}

const OVERVIEW_COLUMNS = [
  ['net_sales_paise', 'Sales before tax'], ['issued_taxable_paise', 'Issued before tax'],
  ['credited_taxable_paise', 'Credits before tax'], ['billed_paise', 'Billed'], ['collected_paise', 'Collected'],
  ['outstanding_paise', 'Outstanding'], ['orders', 'Orders'], ['ordered_units', 'Units ordered'],
  ['bills', 'Bills'], ['tips_paise', 'Tips'],
]

const HEADLINE = ['net_sales_paise', 'collected_paise', 'outstanding_paise']

type SummaryProps = { totals: Record<string, number>; comparison: Record<string, number> | null }
function metrics({ totals, comparison }: SummaryProps, headline: boolean) {
  return OVERVIEW_COLUMNS.filter(([key]) => HEADLINE.includes(key) === headline).map(([key, label]) => {
    const before = comparison?.[key]
    const change = before != null ? totals[key] - before : null
    const percent = change && before && before > 0 ? ` (${Math.round(Math.abs(change) / before * 100)}%)` : ''
    return <div key={key}><span>{label}</span><strong>{show(key, totals[key])}</strong>
      {change != null && <small>{change === 0 ? 'Same as the prior period' : `${show(key, Math.abs(change))}${percent} ${change > 0 ? 'more' : 'less'} than the prior period`}</small>}
    </div>
  })
}

export function OverviewSummary(props: SummaryProps) {
  const { bills, issued_taxable_paise } = props.totals
  const average = bills > 0 && Number.isSafeInteger(issued_taxable_paise) ? Math.round(issued_taxable_paise / bills) : null
  return <div className="reports-totals report-headlines" aria-label="Outlet overview">
    {metrics(props, true)}
    <div><span>Average bill before tax</span><strong>{average == null ? '—' : rupees(average)}</strong><small>Before credits</small></div>
  </div>
}

export function OverviewReport({ rows, ...props }: SummaryProps & { rows: Row[] }) {
  if (!rows.length) return <div className="report-empty-state" role="status">
    <ChartNoAxesCombined size={26} aria-hidden />
    <strong>No activity in this period.</strong>
    <span>Choose the last 7 or 30 days to check earlier orders and bills.</span>
  </div>
  return <>
    <div className="reports-totals report-secondary">{metrics(props, false)}</div>
    <h3>Daily activity</h3>
    <div className="reports-table" tabIndex={0} role="region" aria-label="Daily activity">
      <table>
        <thead><tr><th scope="col">Business date</th>{OVERVIEW_COLUMNS.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
        <tbody>{rows.map(row => <tr key={row.day}><th scope="row">{dateLabel(row.day, 'weekday')}</th>
          {OVERVIEW_COLUMNS.map(([key]) => <td key={key}>{show(key, Number(row[key]))}</td>)}</tr>)}</tbody>
      </table>
    </div>
  </>
}

export function GroupOverview({ outlets, totals, columns = OVERVIEW_COLUMNS, title = 'All outlets overview' }: {
  outlets: Row[]; totals: Record<string, number>; columns?: string[][]; title?: string
}) {
  if (!outlets.length) return <p className="staff-muted">No outlets in this restaurant group.</p>
  return <div className="reports-table" tabIndex={0} role="region" aria-label={title}>
    <table>
      <thead><tr><th scope="col">Outlet</th>{columns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
      <tbody>{outlets.map(outlet => <tr key={outlet.outlet_id}>
        <th scope="row">{outlet.outlet_name}</th>
        {columns.map(([key]) => <td key={key}>{show(key, Number(outlet[key]))}</td>)}
      </tr>)}</tbody>
      <tfoot><tr><th scope="row">All outlets</th>{columns.map(([key]) => <td key={key}>{show(key, totals[key])}</td>)}</tr></tfoot>
    </table>
  </div>
}
